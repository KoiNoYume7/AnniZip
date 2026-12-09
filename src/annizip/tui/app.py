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

import argparse
import math
import threading
from datetime import datetime
from pathlib import Path, PurePath

from rich.text import Text

from textual import on, work
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import (
    Grid,
    Horizontal,
    Vertical,
    VerticalScroll,
)
from textual.theme import Theme
from textual.widgets import (
    Button,
    DataTable,
    Footer,
    Input,
    RichLog,
    Static,
    TabbedContent,
    TabPane,
)

from .. import __version__
from .. import extractor
from ..inspector import inspect_archive
from ..models import ArchiveInfo, ExtractionPlan
from ..fsinfo import VolumeInfo, existing as existing_path, volume_info
from ..planner import allocated, create_plan

from .screens import ConsumeScreen, ErrorScreen, OpenArchiveScreen
from .widgets import (
    AMBER,
    EMBER,
    FAINT,
    GIB,
    LILAC,
    MINT,
    MUTED,
    ROSE,
    TEXT,
    ExtractMonitor,
    MetricCard,
    ModeCard,
    NavItem,
    StorageBar,
    Timeline,
    format_size,
    gradient,
    meter,
    splash,
)


EMBER_THEME = Theme(
    name="annizip-ember",
    primary=EMBER,
    secondary=LILAC,
    accent=LILAC,
    foreground=TEXT,
    background="#0E0B14",
    surface="#17131F",
    panel="#211B2C",
    success=MINT,
    warning=AMBER,
    error=ROSE,
    dark=True,
    variables={
        "footer-background": "#0E0B14",
        "footer-key-foreground": EMBER,
        "footer-description-foreground": MUTED,
        "block-cursor-background": "#3A2A3A",
        "block-cursor-foreground": TEXT,
        "block-cursor-text-style": "none",
        "input-selection-background": "#FF8A5B 35%",
        "scrollbar": "#2F2740",
        "scrollbar-hover": "#463A5C",
        "scrollbar-active": EMBER,
        "scrollbar-background": "#0E0B14",
        "scrollbar-corner-color": "#0E0B14",
    },
)


NAVIGATION = (
    ("Overview", "1", "overview", "◈"),
    ("Contents", "2", "contents", "≡"),
    ("Extraction plan", "3", "planner", "◇"),
    ("Extract", "4", "extract", "⇣"),
    ("Engine logs", "5", "logs", "›_"),
)


def short_parent(path: Path, keep: int = 2) -> str:
    """``C:\\a\\b\\c\\d`` → ``…\\c\\d\\`` for a compact breadcrumb."""

    parts = PurePath(path).parent.parts
    sep = "\\" if "\\" in str(path) else "/"

    if len(parts) <= keep:
        return str(PurePath(path).parent).rstrip(sep) + sep

    return "…" + sep + sep.join(parts[-keep:]) + sep


class AnniZipApp(App):

    TITLE = "AnniZip"
    SUB_TITLE = f"v{__version__}"

    CSS_PATH = "theme.tcss"

    BINDINGS = [
        ("ctrl+o", "open_archive", "Open"),
        ("ctrl+r", "refresh_archive", "Refresh"),
        ("ctrl+p", "show_plan", "Plan"),
        ("ctrl+l", "show_logs", "Logs"),
        ("ctrl+q", "quit", "Quit"),
        *(
            Binding(key, f"goto('{target}')", label, show=False)
            for label, key, target, _ in NAVIGATION
        ),
    ]

    def __init__(
        self,
        archive_path: Path | None = None,
    ):
        super().__init__()

        self.archive_path = archive_path
        self.archive: ArchiveInfo | None = None
        self.plan: ExtractionPlan | None = None
        self.loading = False

        # Extraction state
        self.journal: extractor.Journal | None = None
        self.extract_mode = "copy"
        self.extracting = False
        self.consumed = False
        self.cancel_event: threading.Event | None = None
        self.quit_requested = False

        self.register_theme(EMBER_THEME)
        self.theme = EMBER_THEME.name

    def compose(self) -> ComposeResult:

        # ── Top bar ──────────────────────────────────

        with Horizontal(id="topbar"):
            brand = gradient("▀▄▀▄ ", LILAC, EMBER)
            brand.append("annizip", style=f"bold {TEXT}")
            brand.append(f"  v{__version__}", style=FAINT)
            yield Static(brand, id="brand")

            yield Static(
                Text("no archive loaded", style=FAINT),
                id="archive-title",
            )
            yield Static(" READ-ONLY ", id="mode-status")
            yield Static("", id="engine-status")
            yield Static("", id="clock")

        with Horizontal(id="body"):

            # ── Sidebar ──────────────────────────────

            with Vertical(id="sidebar"):
                yield Static("NAVIGATE", classes="side-heading")

                for label, key, target, icon in NAVIGATION:
                    yield NavItem(label, key, target, icon)

                yield Static(classes="side-spacer")

                yield Static("ARCHIVE", classes="side-heading")
                yield Static(
                    Text("Nothing open yet.", style=FAINT),
                    id="side-info",
                )
                yield Button(
                    "Open archive",
                    id="open-archive",
                    variant="primary",
                )
                yield Button(
                    "Refresh",
                    id="refresh",
                    disabled=True,
                )

            # ── Views ────────────────────────────────

            with TabbedContent(initial="overview", id="main-tabs"):

                with TabPane("Overview", id="overview"):
                    with VerticalScroll(classes="page"):

                        yield Static(splash(), id="empty-state")

                        with Vertical(id="overview-loaded"):
                            yield Static(
                                "",
                                id="overview-resume",
                                classes="hero resume-banner",
                            )
                            yield Static(
                                "",
                                id="overview-status",
                                classes="hero",
                            )

                            with Grid(id="archive-metrics"):
                                yield MetricCard(
                                    "PACKED", id="packed-size",
                                    classes="-ember",
                                )
                                yield MetricCard(
                                    "UNPACKED", id="unpacked-size",
                                    classes="-lilac",
                                )
                                yield MetricCard(
                                    "SAVED BY COMPRESSION",
                                    id="compression",
                                    classes="-mint",
                                )
                                yield MetricCard(
                                    "LARGEST FILE", id="largest-file",
                                    classes="-amber",
                                )
                                yield MetricCard(
                                    "FILES", id="file-count",
                                    classes="-lilac",
                                )
                                yield MetricCard(
                                    "DIRECTORIES", id="directory-count",
                                    classes="-ember",
                                )

                            with Vertical(
                                id="storage-panel", classes="panel"
                            ):
                                yield StorageBar(
                                    "Disk before extraction",
                                    id="storage-before",
                                )
                                yield StorageBar(
                                    "Disk after extraction",
                                    id="storage-after",
                                )

                with TabPane("Contents", id="contents"):
                    with Vertical(classes="page"):

                        with Horizontal(id="search-row"):
                            yield Input(
                                placeholder="⌕  filter entries by name…",
                                id="file-search",
                            )
                            yield Static(
                                "0 entries",
                                id="search-count",
                            )

                        yield DataTable(
                            id="file-table",
                            zebra_stripes=True,
                            cursor_type="row",
                        )

                with TabPane("Extraction plan", id="planner"):
                    with VerticalScroll(classes="page"):

                        with Horizontal(
                            id="plan-controls", classes="panel"
                        ):
                            with Vertical(classes="input-group"):
                                yield Static(
                                    "Free space override · GiB",
                                    classes="field-label",
                                )
                                yield Input(
                                    placeholder="auto-detect",
                                    id="free-space",
                                    type="number",
                                )

                            with Vertical(classes="input-group"):
                                yield Static(
                                    "Safety reserve · GiB",
                                    classes="field-label",
                                )
                                yield Input(
                                    value="5",
                                    id="reserve",
                                    type="number",
                                )

                            yield Button(
                                "▶ Simulate",
                                id="simulate",
                                variant="primary",
                                disabled=True,
                            )

                        yield Static(
                            Text(
                                "Open an archive to simulate "
                                "an extraction.",
                                style=MUTED,
                            ),
                            id="plan-result",
                            classes="hero",
                        )

                        with Grid(id="plan-metrics"):
                            yield MetricCard(
                                "FREE AT START", id="initial-free",
                                classes="-lilac",
                            )
                            yield MetricCard(
                                "LOWEST POINT", id="minimum-free",
                                classes="-ember",
                            )
                            yield MetricCard(
                                "FREE AT END", id="final-free",
                                classes="-mint",
                            )

                        with Horizontal(id="plan-insights"):
                            with Vertical(
                                id="timeline-panel", classes="panel"
                            ):
                                yield Timeline(id="timeline")
                                yield Static(
                                    "", id="timeline-legend"
                                )

                            yield Static(
                                Text("—", style=FAINT),
                                id="critical-entry",
                                classes="panel",
                            )

                        yield DataTable(
                            id="plan-table",
                            zebra_stripes=True,
                            cursor_type="row",
                        )

                with TabPane("Extract", id="extract"):
                    with VerticalScroll(classes="page"):

                        with Horizontal(
                            id="extract-resume", classes="hero resume-banner"
                        ):
                            yield Static("", id="extract-resume-text")
                            yield Button(
                                "⟳ Resume",
                                id="resume-extract",
                                variant="primary",
                            )

                        with Horizontal(id="mode-picker"):
                            yield ModeCard(
                                "copy",
                                "Copy",
                                "A normal extraction. The archive is "
                                "only read, never touched.",
                                id="mode-copy",
                                classes="-selected",
                            )
                            yield ModeCard(
                                "in-place",
                                "In-place",
                                "Consumes the archive as it goes, so "
                                "it needs room for about one file.",
                                id="mode-in-place",
                            )

                        with Horizontal(
                            id="destination-row", classes="panel"
                        ):
                            with Vertical(classes="input-group"):
                                yield Static(
                                    "Extract into",
                                    classes="field-label",
                                )
                                yield Input(
                                    placeholder="destination folder",
                                    id="destination",
                                )

                            yield Button(
                                "▶ Start",
                                id="start-extract",
                                variant="primary",
                                disabled=True,
                            )
                            yield Button(
                                "❚❚ Pause",
                                id="pause-extract",
                            )
                            yield Button(
                                "✔ Verify",
                                id="verify-archive",
                                disabled=True,
                            )

                        yield ExtractMonitor(
                            id="monitor", classes="panel"
                        )

                with TabPane("Engine logs", id="logs"):
                    with Vertical(classes="page"):
                        yield RichLog(
                            id="engine-log",
                            highlight=False,
                            markup=False,
                            wrap=True,
                        )

        yield Footer()

    # ── Lifecycle ────────────────────────────────────

    def on_mount(self):

        # Every lookup goes through the main screen: while a modal is
        # open, app-level queries would search the modal instead, and
        # background work (loading, extraction) can land at any time.
        self.main = self.screen

        titles = {
            "#storage-panel": ("storage", ""),
            "#plan-controls": ("simulation", "enter ↵ to rerun"),
            "#timeline-panel": ("free space over time", ""),
            "#critical-entry": ("tightest step", ""),
            "#plan-table": ("extraction sequence", ""),
            "#engine-log": ("engine", ""),
            "#file-table": ("entries", ""),
            "#destination-row": ("destination", ""),
            "#monitor": ("progress", ""),
        }

        for selector, (title, subtitle) in titles.items():
            widget = self.main.query_one(selector)
            widget.border_title = title
            widget.border_subtitle = subtitle

        file_table = self.main.query_one("#file-table", DataTable)
        file_table.add_column("Name", key="name")
        file_table.add_column(Text("Size", justify="right"), key="size")
        file_table.add_column(Text("Packed", justify="right"), key="packed")
        file_table.add_column("Ratio", key="ratio")
        file_table.add_column("CRC32", key="crc")

        plan_table = self.main.query_one("#plan-table", DataTable)
        plan_table.add_column(Text("#", justify="right"), key="index")
        plan_table.add_column("Entry", key="entry")
        plan_table.add_column(Text("Extract", justify="right"), key="extract")
        plan_table.add_column(Text("Reclaim", justify="right"), key="reclaim")
        plan_table.add_column(Text("Low point", justify="right"), key="low")
        plan_table.add_column(Text("Free after", justify="right"), key="after")

        # Held directly: while a modal is open, app-level
        # queries search the modal, not the main screen.
        self.clock = self.main.query_one("#clock", Static)
        self.status_pill = self.main.query_one("#engine-status", Static)
        self.mode_pill = self.main.query_one("#mode-status", Static)
        self.monitor = self.main.query_one("#monitor", ExtractMonitor)
        self.refresh_controls()
        self.update_resume_banners()

        self.set_status("ready")
        self.tick_clock()
        self.set_interval(1, self.tick_clock)
        self.highlight_nav("overview")

        self.write_log("OK", "AnniZip engine initialized.")
        self.write_log("INFO", "Read-only mode enabled.")

        if self.archive_path:
            self.start_load(self.archive_path)

    def tick_clock(self):
        self.clock.update(datetime.now().strftime("%H:%M"))

    # ── Logging & status ─────────────────────────────

    def write_log(self, level: str, message: str):

        colors = {
            "OK": MINT,
            "INFO": LILAC,
            "WARN": AMBER,
            "ERROR": ROSE,
        }

        color = colors.get(level, TEXT)
        timestamp = datetime.now().strftime("%H:%M:%S")

        line = Text(f"{timestamp}  ", style=FAINT)
        line.append(f" {level:^5} ", style=f"bold #120E18 on {color}")
        line.append("  ")
        line.append(message, style=TEXT if level != "ERROR" else ROSE)

        self.main.query_one("#engine-log", RichLog).write(line)

    def set_status(self, state: str):

        labels = {
            "ready": "● READY",
            "busy": "◌ INSPECTING",
            "extracting": "◐ EXTRACTING",
            "paused": "❚❚ PAUSED",
            "done": "✔ DONE",
            "error": "✕ ERROR",
        }

        self.status_pill.set_classes(f"-{state}")
        self.status_pill.update(f" {labels[state]} ")

    def set_mode_pill(self, danger: bool):
        self.mode_pill.set_class(danger, "-danger")
        self.mode_pill.update(" IN-PLACE " if danger else " READ-ONLY ")

    # ── Navigation ───────────────────────────────────

    def highlight_nav(self, target: str):
        for item in self.main.query(NavItem):
            item.set_class(item.target == target, "-active")

    def action_goto(self, target: str):
        self.main.query_one("#main-tabs", TabbedContent).active = target

    @on(NavItem.Selected)
    def nav_selected(self, event: NavItem.Selected):
        self.action_goto(event.target)

    @on(TabbedContent.TabActivated)
    def tab_activated(self, event: TabbedContent.TabActivated):
        self.highlight_nav(event.tabbed_content.active)

    # ── Archive loading ──────────────────────────────

    def start_load(self, path: Path):

        if self.loading:
            self.notify(
                "An archive is already being loaded.",
                severity="warning",
            )
            return

        self.loading = True
        self.refresh_controls()

        self.set_status("busy")
        self.write_log("INFO", f"Opening {path}")

        self.load_archive(path)

    @work(thread=True)
    def load_archive(self, path: Path):

        try:
            path, journal = self.locate_journal(Path(path))

            if journal is not None and not journal.finished:
                # The central directory may already be gone; the
                # journal is the index now. Show what is left.
                archive = ArchiveInfo(
                    path=journal.archive,
                    archive_size=(
                        journal.archive.stat().st_size
                        if journal.archive.exists() else 0
                    ),
                    entries=tuple(journal.entries[journal.completed:]),
                )
            else:
                archive = inspect_archive(path)

        except Exception as error:
            self.call_from_thread(self.archive_failed, str(error))
            return

        self.call_from_thread(self.archive_loaded, archive, journal)

    @staticmethod
    def locate_journal(path: Path):
        """Accept an archive or its journal; return both if present."""

        if path.name.endswith(extractor.JOURNAL_SUFFIX):
            journal = extractor.Journal.load(path)
            return journal.archive, journal

        return path, extractor.find_journal(path)

    def finish_loading(self):
        self.loading = False

        self.refresh_controls()

    def archive_failed(self, message: str):

        self.finish_loading()
        self.set_status("error")
        self.write_log("ERROR", message)
        self.push_screen(ErrorScreen(message))

    def archive_loaded(
        self,
        archive: ArchiveInfo,
        journal: extractor.Journal | None = None,
    ):

        self.archive = archive
        self.archive_path = archive.path
        self.plan = None
        self.journal = journal
        self.consumed = False

        self.finish_loading()

        title = Text(short_parent(archive.path), style=FAINT)
        title.append(archive.path.name, style=f"bold {TEXT}")
        self.main.query_one("#archive-title", Static).update(title)

        info = Text(archive.path.name, style=f"bold {TEXT}")
        info.append(f"\n{len(archive.entries):,} entries", style=MUTED)
        info.append(
            f"\n{format_size(archive.archive_size)} on disk",
            style=MUTED,
        )
        self.main.query_one("#side-info", Static).update(info)

        self.main.query_one("#body").add_class("-loaded")

        self.write_log("OK", "Archive metadata loaded.")
        self.write_log("OK", "Entry paths validated.")
        self.write_log(
            "INFO",
            f"{archive.file_count} files, "
            f"{archive.directory_count} directories.",
        )

        self.update_overview()
        self.update_contents(
            self.main.query_one("#file-search", Input).value
        )
        self.simulate()

        if self.plan is not None:
            self.set_status("ready")

        self.main.query_one("#destination", Input).value = str(
            journal.destination if journal
            else extractor.default_destination(archive.path)
        )
        self.monitor.reset()

        if journal is not None:
            self.extract_mode = "in-place"
            self.write_log(
                "WARN",
                f"Interrupted in-place extraction found: "
                f"{journal.completed}/{journal.total} entries done.",
            )
            self.set_status("paused")
        else:
            # Default to the safe mode unless only in-place fits.
            self.extract_mode = "copy"
            if not self.copy_fits() and self.plan and self.plan.feasible:
                self.extract_mode = "in-place"

        self.update_resume_banners()
        self.update_extract_view()

    # ── Overview ─────────────────────────────────────

    def metric(self, selector: str, value: str, caption: str = ""):
        self.main.query_one(selector, MetricCard).set_value(value, caption)

    def update_overview(self):

        if not self.archive:
            return

        archive = self.archive

        self.metric(
            "#packed-size",
            format_size(archive.compressed_size),
            "compressed payload",
        )

        self.metric(
            "#unpacked-size",
            format_size(archive.extracted_size),
            "after extraction",
        )

        savings = 0.0

        if archive.extracted_size:
            savings = 1 - archive.compressed_size / archive.extracted_size

        bar = meter(max(0.0, savings), 18, LILAC, MINT, char="▬")
        self.metric("#compression", f"{savings:.1%}", bar)

        largest = archive.largest_file

        self.metric(
            "#largest-file",
            format_size(largest.size) if largest else "—",
            Text(
                PurePath(largest.name).name if largest else "",
                overflow="ellipsis",
                no_wrap=True,
            ),
        )

        self.metric("#file-count", f"{archive.file_count:,}", "regular files")
        self.metric(
            "#directory-count",
            f"{archive.directory_count:,}",
            "folders",
        )

    # ── Contents browser ─────────────────────────────

    def update_contents(self, search: str = ""):

        table = self.main.query_one("#file-table", DataTable)
        table.clear()

        if not self.archive:
            return

        search = search.casefold()

        entries = sorted(
            self.archive.entries,
            key=lambda entry: (
                not entry.is_directory,
                entry.name.casefold(),
            ),
        )

        count = 0

        for entry in entries:

            if search not in entry.name.casefold():
                continue

            if entry.is_directory:
                name = Text("▸ ", style=LILAC)
                name.append(entry.name, style=f"bold {LILAC}")
                ratio = Text("")
            else:
                folder, _, base = entry.name.rpartition("/")
                name = Text("  ")
                if folder:
                    name.append(folder + "/", style=MUTED)
                name.append(base, style=TEXT)

                saved = (
                    1 - entry.compressed_size / entry.size
                    if entry.size
                    else 0.0
                )
                ratio = meter(max(0.0, saved), 8, LILAC, MINT, char="▬")
                ratio.append(f" {max(0.0, saved):>4.0%}", style=MUTED)

            table.add_row(
                name,
                Text(format_size(entry.size), justify="right"),
                Text(
                    format_size(entry.compressed_size),
                    style=MUTED,
                    justify="right",
                ),
                ratio,
                Text(f"{entry.crc:08X}", style=FAINT),
            )

            count += 1

        counter = Text(f"{count:,}", style=f"bold {EMBER}")
        counter.append(f" / {len(entries):,} entries", style=MUTED)
        self.main.query_one("#search-count", Static).update(counter)

    # ── Planner ──────────────────────────────────────

    def read_number(
        self,
        selector: str,
        default: float | None,
    ) -> float | None:

        value = self.main.query_one(selector, Input).value.strip()

        if not value:
            return default

        number = float(value)

        if not math.isfinite(number) or number < 0:
            raise ValueError(
                "Storage values must be finite "
                "and non-negative."
            )

        return number

    def simulate(self):

        if not self.archive or self.loading:
            return

        try:
            free = self.read_number("#free-space", None)
            reserve = self.read_number("#reserve", 5)

            self.plan = create_plan(
                self.archive,
                free_space=(
                    int(free * GIB)
                    if free is not None
                    else None
                ),
                safety_margin=int(reserve * GIB),
                cluster_size=self.volume(self.archive.path.parent).cluster_size,
            )

        except (ValueError, OSError) as error:
            self.plan = None
            self.clear_plan()
            self.set_status("error")
            self.write_log("ERROR", str(error))
            self.push_screen(ErrorScreen(str(error)))
            return

        if not self.journal:
            self.set_status("ready")
        self.update_plan()
        self.update_extract_view()
        self.write_log("OK", "Extraction sequence generated.")

        if self.plan.feasible:
            self.write_log("OK", "Storage requirements satisfied.")
        else:
            self.write_log(
                "WARN",
                "Additional space required: "
                + format_size(self.plan.additional_space_required),
            )

    def set_verdict(self, content, style: str | None):

        for selector in ("#plan-result", "#overview-status"):
            widget = self.main.query_one(selector, Static)
            widget.remove_class("success-panel", "warning-panel")
            if style:
                widget.add_class(style)
            widget.update(content)

    def clear_plan(self):

        for selector in ("#initial-free", "#minimum-free", "#final-free"):
            self.metric(selector, "—")

        self.main.query_one("#plan-table", DataTable).clear()
        self.main.query_one("#timeline", Timeline).data = ()
        self.main.query_one("#timeline-legend", Static).update("")
        self.main.query_one("#critical-entry", Static).update(
            Text("—", style=FAINT)
        )

        for bar in self.main.query(StorageBar):
            bar.clear()

        self.set_verdict(
            Text("No valid extraction plan.", style=MUTED),
            None,
        )

    def verdict_text(self, plan: ExtractionPlan) -> Text:

        if plan.feasible:
            text = Text("✔  Ready to extract", style=f"bold {MINT}")
            text.append("\n\n")
            text.append("Free space never drops below ", style=MUTED)
            text.append(format_size(plan.minimum_free), style=f"bold {TEXT}")
            text.append(" — comfortably above your ", style=MUTED)
            text.append(format_size(plan.safety_margin), style=TEXT)
            text.append(" reserve.", style=MUTED)
            return text

        required = plan.additional_space_required

        text = Text("▲  Not enough space", style=f"bold {AMBER}")
        text.append("\n\n")
        text.append("Free up ", style=MUTED)
        text.append(format_size(required), style=f"bold {TEXT}")
        text.append(" more. At its tightest, free space dips to ", style=MUTED)
        text.append(format_size(plan.minimum_free), style=f"bold {ROSE}")
        text.append(" against a ", style=MUTED)
        text.append(format_size(plan.safety_margin), style=TEXT)
        text.append(" reserve.", style=MUTED)
        return text

    def update_plan(self):

        plan = self.plan

        if not plan:
            return

        self.metric(
            "#initial-free",
            format_size(plan.initial_free),
            "before the first entry",
        )
        self.metric(
            "#minimum-free",
            format_size(plan.minimum_free),
            f"reserve {format_size(plan.safety_margin)}",
        )
        self.metric(
            "#final-free",
            format_size(plan.final_free),
            "after the last entry",
        )

        self.main.query_one("#storage-before", StorageBar).set_storage(
            plan.archive.archive_size,
            plan.initial_free,
        )
        self.main.query_one("#storage-after", StorageBar).set_storage(
            plan.archive.extracted_size,
            plan.final_free,
        )

        self.set_verdict(
            self.verdict_text(plan),
            "success-panel" if plan.feasible else "warning-panel",
        )

        # Timeline sparkline of free space while each entry is written.
        self.main.query_one("#timeline", Timeline).data = tuple(
            float(step.free_during) for step in plan.steps
        )

        legend = Text("■ lowest ", style=ROSE)
        legend.append(format_size(plan.minimum_free), style=MUTED)
        legend.append("     ■ highest ", style=MINT)
        legend.append(
            format_size(max(
                (s.free_during for s in plan.steps),
                default=plan.initial_free,
            )),
            style=MUTED,
        )
        self.main.query_one("#timeline-legend", Static).update(legend)

        critical = plan.critical_step
        panel = self.main.query_one("#critical-entry", Static)

        if critical:
            folder, _, base = critical.entry.name.rpartition("/")

            text = Text(base, style=f"bold {EMBER}")
            if folder:
                text.append(f"\n{folder}/", style=FAINT)
            text.append("\n")

            rows = (
                ("step", f"{critical.index} / {len(plan.steps)}"),
                ("size", format_size(critical.entry.size)),
                ("free before", format_size(critical.free_before)),
                ("free during", format_size(critical.free_during)),
            )

            for key, value in rows:
                text.append(f"\n{key:<13}", style=MUTED)
                text.append(value, style=TEXT)

            panel.update(text)
        else:
            panel.update(Text("No entries.", style=FAINT))

        table = self.main.query_one("#plan-table", DataTable)
        table.clear()

        for step in plan.steps:

            safe = step.free_during >= plan.safety_margin
            critical_row = critical is not None and step is critical

            entry = Text(
                "◆ " if critical_row else "  ",
                style=EMBER,
            )
            entry.append(
                step.entry.name,
                style=f"bold {EMBER}" if critical_row else TEXT,
            )

            table.add_row(
                Text(str(step.index), style=FAINT, justify="right"),
                entry,
                Text(format_size(step.entry.size), justify="right"),
                Text(
                    format_size(step.reclaimed),
                    style=MUTED,
                    justify="right",
                ),
                Text(
                    format_size(step.free_during),
                    style=MINT if safe else AMBER,
                    justify="right",
                ),
                Text(format_size(step.free_after), justify="right"),
            )


    # ── Extraction ───────────────────────────────────

    def refresh_controls(self):
        busy = self.loading or self.extracting
        locked = self.journal is not None or self.consumed
        q = self.main.query_one

        q("#open-archive", Button).disabled = busy
        q("#refresh", Button).disabled = (
            busy or self.archive is None or self.consumed
        )
        q("#simulate", Button).disabled = (
            busy or self.archive is None or self.consumed
        )
        q("#start-extract", Button).disabled = (
            busy or self.archive is None or locked
        )
        q("#resume-extract", Button).disabled = busy
        q("#verify-archive", Button).disabled = (
            busy or self.archive is None or locked
        )
        q("#verify-archive").display = not self.extracting
        q("#start-extract").display = not self.extracting
        q("#pause-extract").display = self.extracting
        q("#pause-extract", Button).disabled = False
        q("#destination", Input).disabled = busy or locked

        for card in self.main.query(ModeCard):
            card.disabled = busy or locked

    def reserve_bytes(self) -> int:
        try:
            reserve = self.read_number("#reserve", 5)
        except ValueError:
            reserve = 5
        return int((reserve or 0) * GIB)

    def destination_path(self) -> Path | None:
        raw = self.main.query_one("#destination", Input).value
        raw = raw.strip().strip('"')
        return Path(raw).expanduser().resolve() if raw else None

    def volume(self, path: Path) -> VolumeInfo:
        """Volume details, cached per existing folder (it's asked per keystroke)."""
        key = str(existing_path(path))
        cache = self.__dict__.setdefault("_volumes", {})
        if key not in cache:
            cache[key] = volume_info(Path(key))
        return cache[key]

    def copy_need(self, destination: Path) -> int:
        cluster = self.volume(destination).cluster_size
        return sum(
            allocated(e.size, cluster)
            for e in self.archive.entries if not e.is_directory
        )

    def copy_fits(self) -> bool:
        if not self.archive:
            return False
        destination = self.destination_path() or self.archive.path.parent
        free = extractor.free_space(destination)
        return free - self.copy_need(destination) >= self.reserve_bytes()

    def update_extract_view(self):
        for card in self.main.query(ModeCard):
            card.set_class(card.mode == self.extract_mode, "-selected")
            card.refresh()

        start = self.main.query_one("#start-extract", Button)
        in_place = self.extract_mode == "in-place"
        start.label = "▶ Consume & extract" if in_place else "▶ Extract"
        start.variant = "error" if in_place else "primary"

        archive = self.archive
        if archive is None or self.consumed:
            return

        destination = self.destination_path() or archive.path.parent
        reserve = self.reserve_bytes()
        free = extractor.free_space(destination)

        def verdict(ok: bool, good: str, bad: str) -> Text:
            return Text(
                f"✔ {good}" if ok else f"✕ {bad}",
                style=MINT if ok else ROSE,
            )

        volume = self.volume(destination)

        # Copy: the whole unpacked size (in whole clusters) must fit.
        try:
            extractor.check_destination(
                archive.entries, destination, in_place=False,
            )
            on_disk = self.copy_need(destination)
            need = on_disk + reserve
            copy = Text("needs ", style=MUTED)
            copy.append(format_size(on_disk), style=TEXT)
            copy.append(" + reserve   ", style=MUTED)
            copy.append_text(verdict(
                free >= need,
                "fits",
                f"short by {format_size(need - free)}",
            ))
        except extractor.UnsafeDestination as error:
            copy = Text(f"✕ {error}", style=ROSE)
        self.main.query_one("#mode-copy", ModeCard).set_requirement(copy)

        # In-place: same drive, a trustworthy drive, and the plan's low
        # point above the reserve.
        place = Text("lowest free ", style=MUTED)
        try:
            problem = volume.in_place_problem()
            if not extractor.same_volume(archive.path.parent, destination):
                place = Text(
                    "✕ destination must be on the archive's drive",
                    style=ROSE,
                )
            elif problem:
                place = Text(
                    f"✕ not safe on this drive ({volume.fs_type}"
                    f"{', network' if volume.remote else ''})",
                    style=ROSE,
                )
            else:
                plan = create_plan(
                    archive, free_space=free, safety_margin=reserve,
                    cluster_size=volume.cluster_size,
                )
                place.append(format_size(max(0, plan.minimum_free)), style=TEXT)
                place.append("   ")
                place.append_text(verdict(
                    plan.feasible,
                    "fits",
                    f"short by {format_size(plan.additional_space_required)}",
                ))
        except (OSError, ValueError) as error:
            place = Text(f"✕ {error}", style=ROSE)

        self.main.query_one("#mode-in-place", ModeCard).set_requirement(place)

    def update_resume_banners(self):
        journal = self.journal

        for selector in ("#overview-resume", "#extract-resume"):
            self.main.query_one(selector).display = journal is not None

        if journal is None:
            return

        text = Text("⟳  Interrupted in-place extraction", style=f"bold {AMBER}")
        text.append("\n\n")
        text.append(f"{journal.completed:,} of {journal.total:,}", style=f"bold {TEXT}")
        text.append(" entries are already in ", style=MUTED)
        text.append(str(journal.destination), style=TEXT)
        text.append(
            ". The archive is partly consumed; resuming picks up "
            "exactly where it stopped.",
            style=MUTED,
        )

        self.main.query_one("#extract-resume-text", Static).update(text)

        overview = text.copy()
        overview.append("  Press ", style=MUTED)
        overview.append("4", style=f"bold {EMBER}")
        overview.append(" to continue.", style=MUTED)
        self.main.query_one("#overview-resume", Static).update(overview)

    @on(ModeCard.Chosen)
    def mode_chosen(self, event: ModeCard.Chosen):
        self.extract_mode = event.mode
        self.update_extract_view()

    def start_extraction(self):
        if not self.archive or self.extracting or self.loading:
            return

        destination = self.destination_path()
        if destination is None:
            self.notify("Choose a destination folder first.", severity="warning")
            return

        if self.extract_mode == "copy":
            self.run_extraction("copy", destination)
            return

        def confirmed(ok: bool | None):
            if ok:
                self.run_extraction("in-place", destination)

        self.push_screen(
            ConsumeScreen(
                self.archive.path, destination, len(self.archive.entries)
            ),
            confirmed,
        )

    def resume_extraction(self):
        if self.extracting or not self.journal:
            return

        try:
            journal = extractor.Journal.load(self.journal.path)
        except extractor.ExtractionError as error:
            self.push_screen(ErrorScreen(str(error)))
            return

        self.run_extraction("in-place", journal.destination, journal)

    def run_extraction(
        self,
        mode: str,
        destination: Path,
        journal: extractor.Journal | None = None,
    ):
        self.extracting = True
        self.cancel_event = threading.Event()

        self.refresh_controls()
        self.set_status("extracting")
        self.set_mode_pill(mode == "in-place")

        self.monitor.begin(
            archive_total=(
                journal.original_size if journal else self.archive.archive_size
            ),
            already_done=journal.bytes_completed if journal else 0,
        )

        verb = "Resuming" if journal else "Starting"
        self.write_log("INFO", f"{verb} {mode} extraction into {destination}")
        self.action_goto("extract")

        self.extraction_worker(mode, destination, self.reserve_bytes(), journal)

    @work(thread=True, exclusive=True, group="extract")
    def extraction_worker(
        self,
        mode: str,
        destination: Path,
        reserve: int,
        journal: extractor.Journal | None,
    ):
        def progress(update: extractor.Progress):
            self.call_from_thread(self.monitor.update_progress, update)

        try:
            if mode == "copy":
                result = extractor.extract_copy(
                    self.archive, destination,
                    reserve=reserve,
                    progress=progress,
                    cancel=self.cancel_event,
                )
            else:
                if journal is None:
                    journal = extractor.start_in_place(
                        self.archive, destination, reserve=reserve,
                    )
                    self.call_from_thread(self.journal_started, journal)

                result = extractor.resume(
                    journal, progress=progress, cancel=self.cancel_event,
                )

        except extractor.ExtractionCancelled:
            self.call_from_thread(self.extraction_stopped, mode, None)
        except Exception as error:
            self.call_from_thread(self.extraction_stopped, mode, str(error))
        else:
            self.call_from_thread(self.extraction_done, result)

    def journal_started(self, journal: extractor.Journal):
        self.journal = journal
        self.write_log("OK", f"Journal written: {journal.path.name}")

    def extraction_stopped(self, mode: str, error: str | None):
        self.extracting = False
        self.set_mode_pill(False)

        if mode == "in-place" and self.archive is not None:
            try:
                self.journal = extractor.find_journal(self.archive.path)
            except extractor.ExtractionError:
                pass

        if error is None:
            self.set_status("paused" if self.journal else "ready")
            note = (
                "Paused at a safe point. Resume any time, even after "
                "closing AnniZip."
                if mode == "in-place" else
                "Copy stopped. Files written so far stay in the "
                "destination; clear them before extracting again."
            )
            self.monitor.finish("paused", Text(note, style=AMBER))
            self.write_log("WARN", "Extraction paused.")
        else:
            self.set_status("error")
            self.monitor.finish("error", Text(error, style=ROSE))
            self.write_log("ERROR", error)

        self.update_resume_banners()
        self.refresh_controls()

        if self.quit_requested:
            self.exit()
        elif error is not None:
            self.push_screen(ErrorScreen(error))

    def extraction_done(self, result: extractor.ExtractionResult):
        self.extracting = False
        self.journal = None
        self.set_mode_pill(False)
        self.set_status("done")

        summary = Text("✔  ", style=f"bold {MINT}")
        summary.append(f"{result.entries:,} entries", style=f"bold {TEXT}")
        summary.append(f" ({format_size(result.bytes_written)}) in ", style=MUTED)
        summary.append(f"{result.seconds:.1f}s", style=TEXT)
        summary.append(" → ", style=MUTED)
        summary.append(str(result.destination), style=TEXT)

        if result.archive_removed:
            self.consumed = True
            summary.append("\n   The archive was consumed and removed.", style=MUTED)
            title = Text(short_parent(self.archive.path), style=FAINT)
            title.append(self.archive.path.name, style=f"{FAINT} strike")
            title.append("  consumed", style=f"bold {MINT}")
            self.main.query_one("#archive-title", Static).update(title)

            info = Text()
            info.append(self.archive.path.name, style=f"{FAINT} strike")
            info.append("\nconsumed", style=f"bold {MINT}")
            info.append(f"\n{result.entries:,} entries extracted", style=MUTED)
            self.main.query_one("#side-info", Static).update(info)

        self.monitor.finish("done", summary)
        self.write_log(
            "OK",
            f"Extracted {result.entries} entries to {result.destination}.",
        )
        self.notify("Extraction complete.", title="AnniZip")

        self.update_resume_banners()
        self.refresh_controls()

        if self.quit_requested:
            self.exit()

    def pause_extraction(self):
        if self.extracting and self.cancel_event is not None:
            self.cancel_event.set()
            self.main.query_one("#pause-extract", Button).disabled = True
            self.write_log("INFO", "Pausing at the next safe point…")

    # ── Verify ───────────────────────────────────────

    def start_verify(self):
        if not self.archive or self.extracting or self.loading or self.journal:
            return

        # Verifying shares the busy state with extraction: one job at a time.
        self.extracting = True
        self.cancel_event = threading.Event()

        self.refresh_controls()
        self.set_status("extracting")
        self.monitor.begin(archive_total=self.archive.archive_size)
        self.write_log("INFO", f"Verifying {self.archive.path.name}")
        self.action_goto("extract")

        self.verify_worker()

    @work(thread=True, exclusive=True, group="extract")
    def verify_worker(self):
        def progress(update: extractor.Progress):
            self.call_from_thread(self.monitor.update_progress, update)

        try:
            result = extractor.verify_archive(
                self.archive, progress=progress, cancel=self.cancel_event,
            )
        except extractor.ExtractionCancelled:
            self.call_from_thread(self.verify_done, None, None)
        except Exception as error:
            self.call_from_thread(self.verify_done, None, str(error))
        else:
            self.call_from_thread(self.verify_done, result, None)

    def verify_done(self, result: extractor.VerifyResult | None, error: str | None):
        self.extracting = False

        if result is None:
            if error:
                self.set_status("error")
                self.monitor.finish("error", Text(error, style=ROSE))
                self.write_log("ERROR", error)
                self.push_screen(ErrorScreen(error))
            else:
                self.set_status("ready")
                self.monitor.finish("paused", Text("Verification stopped.", style=AMBER))
        elif result.ok:
            self.set_status("ready")
            message = Text("✔  Archive is healthy: ", style=f"bold {MINT}")
            message.append(
                f"{result.entries:,} entries decompress and match their "
                f"CRC-32 ({format_size(result.bytes_checked)} in "
                f"{result.seconds:.1f}s).",
                style=MUTED,
            )
            self.monitor.finish("done", message)
            self.write_log("OK", f"Verified {result.entries} entries: all intact.")
        else:
            self.set_status("error")
            message = Text(
                f"✕  {len(result.damaged)} damaged "
                f"{'entry' if len(result.damaged) == 1 else 'entries'}",
                style=f"bold {ROSE}",
            )
            for name, reason in result.damaged[:5]:
                message.append(f"\n   {name}", style=TEXT)
                message.append(f"  {reason}", style=FAINT)
            if len(result.damaged) > 5:
                message.append(f"\n   … and {len(result.damaged) - 5} more", style=FAINT)
            self.monitor.finish("error", message)
            for name, reason in result.damaged:
                self.write_log("ERROR", f"Damaged: {name} ({reason})")

        self.refresh_controls()

        if self.quit_requested:
            self.exit()

    async def action_quit(self):
        if self.extracting:
            self.quit_requested = True
            self.pause_extraction()
            self.notify("Pausing safely, then quitting…")
            return
        self.exit()

    # ── Actions ──────────────────────────────────────

    def action_open_archive(self):

        if self.loading or self.extracting:
            return

        def selected(path):
            if path:
                self.start_load(path)

        self.push_screen(OpenArchiveScreen(), selected)

    def action_refresh_archive(self):
        if self.archive_path and not self.loading and not self.extracting:
            self.start_load(self.archive_path)

    def action_show_plan(self):
        self.action_goto("planner")

    def action_show_logs(self):
        self.action_goto("logs")

    # ── Events ───────────────────────────────────────

    def on_button_pressed(self, event: Button.Pressed):

        match event.button.id:
            case "open-archive":
                self.action_open_archive()
            case "refresh":
                self.action_refresh_archive()
            case "simulate":
                self.simulate()
            case "start-extract":
                self.start_extraction()
            case "resume-extract":
                self.resume_extraction()
            case "pause-extract":
                self.pause_extraction()
            case "verify-archive":
                self.start_verify()

    def on_input_changed(self, event: Input.Changed):

        if event.input.id == "file-search":
            self.update_contents(event.value)
        elif event.input.id == "destination":
            self.update_extract_view()

    def on_input_submitted(self, event: Input.Submitted):

        if event.input.id in ("free-space", "reserve"):
            self.simulate()


def main():

    parser = argparse.ArgumentParser(
        prog="annizip-tui",
        description="AnniZip terminal interface",
    )

    parser.add_argument(
        "archive",
        nargs="?",
        type=Path,
    )

    args = parser.parse_args()

    app = AnniZipApp(args.archive)
    app.run()


if __name__ == "__main__":
    main()

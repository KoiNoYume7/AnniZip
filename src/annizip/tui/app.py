import argparse
import math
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
from ..inspector import inspect_archive
from ..models import ArchiveInfo, ExtractionPlan
from ..planner import create_plan

from .screens import ErrorScreen, OpenArchiveScreen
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
    MetricCard,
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
    ("Engine logs", "4", "logs", "›_"),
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

        titles = {
            "#storage-panel": ("storage", ""),
            "#plan-controls": ("simulation", "enter ↵ to rerun"),
            "#timeline-panel": ("free space over time", ""),
            "#critical-entry": ("tightest step", ""),
            "#plan-table": ("extraction sequence", ""),
            "#engine-log": ("engine", ""),
            "#file-table": ("entries", ""),
        }

        for selector, (title, subtitle) in titles.items():
            widget = self.query_one(selector)
            widget.border_title = title
            widget.border_subtitle = subtitle

        file_table = self.query_one("#file-table", DataTable)
        file_table.add_column("Name", key="name")
        file_table.add_column(Text("Size", justify="right"), key="size")
        file_table.add_column(Text("Packed", justify="right"), key="packed")
        file_table.add_column("Ratio", key="ratio")
        file_table.add_column("CRC32", key="crc")

        plan_table = self.query_one("#plan-table", DataTable)
        plan_table.add_column(Text("#", justify="right"), key="index")
        plan_table.add_column("Entry", key="entry")
        plan_table.add_column(Text("Extract", justify="right"), key="extract")
        plan_table.add_column(Text("Reclaim", justify="right"), key="reclaim")
        plan_table.add_column(Text("Low point", justify="right"), key="low")
        plan_table.add_column(Text("Free after", justify="right"), key="after")

        # Held directly: while a modal is open, app-level
        # queries search the modal, not the main screen.
        self.clock = self.query_one("#clock", Static)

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

        self.query_one("#engine-log", RichLog).write(line)

    def set_status(self, state: str):

        labels = {
            "ready": "● READY",
            "busy": "◌ INSPECTING",
            "error": "✕ ERROR",
        }

        widget = self.query_one("#engine-status", Static)
        widget.set_classes(f"-{state}")
        widget.update(f" {labels[state]} ")

    # ── Navigation ───────────────────────────────────

    def highlight_nav(self, target: str):
        for item in self.query(NavItem):
            item.set_class(item.target == target, "-active")

    def action_goto(self, target: str):
        self.query_one("#main-tabs", TabbedContent).active = target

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

        for selector in ("#open-archive", "#refresh", "#simulate"):
            self.query_one(selector, Button).disabled = True

        self.set_status("busy")
        self.write_log("INFO", f"Opening {path}")

        self.load_archive(path)

    @work(thread=True)
    def load_archive(self, path: Path):

        try:
            archive = inspect_archive(path)
        except Exception as error:
            self.call_from_thread(self.archive_failed, str(error))
            return

        self.call_from_thread(self.archive_loaded, archive)

    def finish_loading(self):
        self.loading = False

        self.query_one("#open-archive", Button).disabled = False

        for selector in ("#refresh", "#simulate"):
            self.query_one(selector, Button).disabled = (
                self.archive is None
            )

    def archive_failed(self, message: str):

        self.finish_loading()
        self.set_status("error")
        self.write_log("ERROR", message)
        self.push_screen(ErrorScreen(message))

    def archive_loaded(self, archive: ArchiveInfo):

        self.archive = archive
        self.archive_path = archive.path
        self.plan = None

        self.finish_loading()

        title = Text(short_parent(archive.path), style=FAINT)
        title.append(archive.path.name, style=f"bold {TEXT}")
        self.query_one("#archive-title", Static).update(title)

        info = Text(archive.path.name, style=f"bold {TEXT}")
        info.append(f"\n{len(archive.entries):,} entries", style=MUTED)
        info.append(
            f"\n{format_size(archive.archive_size)} on disk",
            style=MUTED,
        )
        self.query_one("#side-info", Static).update(info)

        self.query_one("#body").add_class("-loaded")

        self.write_log("OK", "Archive metadata loaded.")
        self.write_log("OK", "Entry paths validated.")
        self.write_log(
            "INFO",
            f"{archive.file_count} files, "
            f"{archive.directory_count} directories.",
        )

        self.update_overview()
        self.update_contents(
            self.query_one("#file-search", Input).value
        )
        self.simulate()

        if self.plan is not None:
            self.set_status("ready")

    # ── Overview ─────────────────────────────────────

    def metric(self, selector: str, value: str, caption: str = ""):
        self.query_one(selector, MetricCard).set_value(value, caption)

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

        table = self.query_one("#file-table", DataTable)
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
        self.query_one("#search-count", Static).update(counter)

    # ── Planner ──────────────────────────────────────

    def read_number(
        self,
        selector: str,
        default: float | None,
    ) -> float | None:

        value = self.query_one(selector, Input).value.strip()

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
            )

        except (ValueError, OSError) as error:
            self.plan = None
            self.clear_plan()
            self.set_status("error")
            self.write_log("ERROR", str(error))
            self.push_screen(ErrorScreen(str(error)))
            return

        self.set_status("ready")
        self.update_plan()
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
            widget = self.query_one(selector, Static)
            widget.remove_class("success-panel", "warning-panel")
            if style:
                widget.add_class(style)
            widget.update(content)

    def clear_plan(self):

        for selector in ("#initial-free", "#minimum-free", "#final-free"):
            self.metric(selector, "—")

        self.query_one("#plan-table", DataTable).clear()
        self.query_one("#timeline", Timeline).data = ()
        self.query_one("#timeline-legend", Static).update("")
        self.query_one("#critical-entry", Static).update(
            Text("—", style=FAINT)
        )

        for bar in self.query(StorageBar):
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

        self.query_one("#storage-before", StorageBar).set_storage(
            plan.archive.archive_size,
            plan.initial_free,
        )
        self.query_one("#storage-after", StorageBar).set_storage(
            plan.archive.extracted_size,
            plan.final_free,
        )

        self.set_verdict(
            self.verdict_text(plan),
            "success-panel" if plan.feasible else "warning-panel",
        )

        # Timeline sparkline of free space while each entry is written.
        self.query_one("#timeline", Timeline).data = tuple(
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
        self.query_one("#timeline-legend", Static).update(legend)

        critical = plan.critical_step
        panel = self.query_one("#critical-entry", Static)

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

        table = self.query_one("#plan-table", DataTable)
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

    # ── Actions ──────────────────────────────────────

    def action_open_archive(self):

        if self.loading:
            return

        def selected(path):
            if path:
                self.start_load(path)

        self.push_screen(OpenArchiveScreen(), selected)

    def action_refresh_archive(self):
        if self.archive_path and not self.loading:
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

    def on_input_changed(self, event: Input.Changed):

        if event.input.id == "file-search":
            self.update_contents(event.value)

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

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

import time

from rich.color import Color, blend_rgb
from rich.text import Text

from textual.app import ComposeResult, RenderResult
from textual.containers import Vertical
from textual.message import Message
from textual.reactive import reactive
from textual.widget import Widget
from textual.widgets import Static


from .. import __author__, __license__
from ..units import GIB, format_size  # noqa: F401  (re-exported)


# ── Palette ──────────────────────────────────────────
# Kept in Python as well as theme.tcss, because Rich
# renderables (bars, logo, table cells) are coloured
# in code rather than through CSS.

LILAC = "#B69CFF"
EMBER = "#FF8A5B"
MINT = "#5EE6A8"
AMBER = "#FFC857"
ROSE = "#FF5D73"
TEXT = "#EDE6F5"
MUTED = "#8C80A3"
FAINT = "#4A4060"
TRACK = "#2A2338"


def gradient(
    text: str,
    start: str = LILAC,
    end: str = EMBER,
) -> Text:
    """Colour each character along a start → end blend."""

    a = Color.parse(start).get_truecolor()
    b = Color.parse(end).get_truecolor()

    result = Text()
    span = max(1, len(text) - 1)

    for index, char in enumerate(text):
        triplet = blend_rgb(a, b, index / span)
        result.append(char, style=Color.from_triplet(triplet).name)

    return result


def meter(
    ratio: float,
    width: int,
    start: str = LILAC,
    end: str = EMBER,
    track: str = TRACK,
    char: str = "█",
) -> Text:
    """A gradient progress bar ``width`` cells wide."""

    ratio = min(1.0, max(0.0, ratio))
    filled = round(ratio * width)

    # A non-zero value always shows at least one cell.
    if ratio > 0 and filled == 0:
        filled = 1

    bar = gradient(char * filled, start, end) if filled else Text()
    bar.append(char * (width - filled), style=track)

    return bar


# ── Logo ─────────────────────────────────────────────

ZIPPER = (
    "▀▄▀▄▀▄▀▄▀▄▀▄▀▄▀▄▀▄▀▄▀▄▀▄▀▄▀▄▀▄▀▄"
    "▀ ▄ ▀  ▄  ▀   ▄   ▀    ▄"
)


def splash() -> Text:
    """The empty-state logo: a zipper coming undone."""

    art = Text(justify="center")
    art.append_text(gradient(ZIPPER))
    art.append("\n\n")
    art.append("a n n i z i p", style=f"bold {TEXT}")
    art.append("\n")
    art.append(
        "storage-aware archive extraction",
        style=MUTED,
    )
    art.append("\n\n\n")
    art.append(" ctrl+o ", style=f"bold #120E18 on {EMBER}")
    art.append("  open an archive to begin", style=MUTED)
    art.append("\n\n\n\n")
    art.append(f"© 2026 {__author__}  ·  {__license__}", style=FAINT)

    return art


# ── Widgets ──────────────────────────────────────────


class MetricCard(Vertical):
    """A labelled number. The unit after the last space is dimmed."""

    def __init__(
        self,
        label: str,
        value: str = "—",
        **kwargs,
    ):
        super().__init__(**kwargs)
        self.label = label
        self.value = value

    def compose(self) -> ComposeResult:
        yield Static(self.label, classes="metric-label")
        yield Static(self._render_value(), classes="metric-value")
        yield Static("", classes="metric-caption")

    def _render_value(self) -> Text:

        number, _, unit = self.value.rpartition(" ")

        if not number:
            return Text(self.value, style=f"bold {TEXT}")

        text = Text(number, style=f"bold {TEXT}")
        text.append(f" {unit}", style=MUTED)
        return text

    def set_value(self, value: str, caption: str = ""):
        self.value = value
        self.query_one(".metric-value", Static).update(
            self._render_value()
        )
        self.query_one(".metric-caption", Static).update(caption)


class StorageBar(Widget):
    """A full-width gradient bar of used vs. free space."""

    used: reactive[int | None] = reactive(None)
    free: reactive[int] = reactive(0)

    def __init__(self, label: str, **kwargs):
        super().__init__(**kwargs)
        self.label = label

    def set_storage(self, used: int, free: int):
        self.free = max(0, free)
        self.used = max(0, used)

    def clear(self):
        self.used = None

    def render(self) -> RenderResult:

        width = max(10, self.size.width)

        head = Text(self.label.upper(), style=f"bold {MUTED}")

        if self.used is None:
            head.append("\n")
            head.append("━" * width, style=TRACK)
            head.append("\n")
            head.append("no data", style=FAINT)
            return head

        total = self.used + self.free
        ratio = self.used / total if total else 0

        percent = Text(f"{ratio:.1%} used", style=MUTED)
        head.append(" " * max(1, width - len(head) - len(percent)))
        head.append_text(percent)

        legend = Text()
        legend.append("■ ", style=EMBER)
        legend.append("data ", style=MUTED)
        legend.append(format_size(self.used), style=TEXT)
        legend.append("     ")
        legend.append("■ ", style=TRACK)
        legend.append("free ", style=MUTED)
        legend.append(format_size(self.free), style=TEXT)

        return Text("\n").join(
            [head, meter(ratio, width, char="━"), legend]
        )


class NavItem(Static):
    """A sidebar entry that switches the main view."""

    class Selected(Message):
        def __init__(self, target: str):
            super().__init__()
            self.target = target

    def __init__(
        self,
        label: str,
        key: str,
        target: str,
        icon: str,
    ):
        super().__init__(id=f"nav-{target}")
        self.label = label
        self.key = key
        self.target = target
        self.icon = icon

    def render(self) -> RenderResult:

        text = Text()
        text.append(f" {self.icon}  ", style="")
        text.append(self.label)

        pad = max(1, self.size.width - len(text) - len(self.key) - 1)
        text.append(" " * pad)
        text.append(self.key, style=FAINT)

        return text

    def on_click(self):
        self.post_message(self.Selected(self.target))


class Timeline(Widget):
    """A multi-row column chart of free space at each step.

    Columns are scaled between the lowest and highest values so
    small dips stay visible, and coloured from rose (tightest) to
    mint (roomiest).
    """

    BLOCKS = " ▁▂▃▄▅▆▇█"

    data: reactive[tuple[float, ...]] = reactive(tuple)

    def render(self) -> RenderResult:

        width = max(1, self.size.width)
        height = max(1, self.size.height)

        if not self.data:
            return Text("no plan yet", style=FAINT)

        # Bucket the data into at most `width` columns, keeping
        # the minimum of each bucket: dips matter most here.
        count = len(self.data)
        columns = min(width, count)
        values = []

        for column in range(columns):
            start = column * count // columns
            end = max(start + 1, (column + 1) * count // columns)
            values.append(min(self.data[start:end]))

        low, high = min(values), max(values)
        spread = high - low

        levels = [
            # Keep a sliver for the minimum so no column vanishes.
            0.12 + 0.88 * ((v - low) / spread) if spread else 1.0
            for v in values
        ]

        a = Color.parse(ROSE).get_truecolor()
        b = Color.parse(MINT).get_truecolor()
        colours = [
            Color.from_triplet(blend_rgb(a, b, level)).name
            for level in levels
        ]

        # Stretch columns to fill the width.
        stretch = max(1, width // columns)

        lines = []
        for row in range(height):
            floor = (height - row - 1) / height
            line = Text()
            for level, colour in zip(levels, colours):
                fill = (level - floor) * height
                index = round(min(1.0, max(0.0, fill)) * 8)
                line.append(self.BLOCKS[index] * stretch, style=colour)
            lines.append(line)

        return Text("\n").join(lines)


class ModeCard(Widget, can_focus=True):
    """One of the two extraction modes, selectable like a radio."""

    BINDINGS = [
        ("enter", "choose", "Select"),
        ("space", "choose", "Select"),
    ]

    class Chosen(Message):
        def __init__(self, mode: str):
            super().__init__()
            self.mode = mode

    def __init__(self, mode: str, title: str, blurb: str, **kwargs):
        super().__init__(**kwargs)
        self.mode = mode
        self.title = title
        self.blurb = blurb
        self.requirement = Text("—", style=FAINT)

    def set_requirement(self, text: Text):
        self.requirement = text
        self.refresh(layout=True)

    def render(self) -> RenderResult:
        selected = self.has_class("-selected")
        accent = ROSE if self.mode == "in-place" else EMBER

        text = Text()
        text.append("◉ " if selected else "○ ", style=accent if selected else FAINT)
        text.append(self.title, style=f"bold {TEXT}")
        text.append("\n")
        text.append(self.blurb, style=MUTED)
        text.append("\n\n")
        text.append_text(self.requirement)
        return text

    def on_click(self):
        self.action_choose()

    def action_choose(self):
        if not self.disabled:
            self.post_message(self.Chosen(self.mode))


def _duration(seconds: float) -> str:
    seconds = int(max(0, seconds))
    hours, rest = divmod(seconds, 3600)
    minutes, seconds = divmod(rest, 60)
    if hours:
        return f"{hours}:{minutes:02}:{seconds:02}"
    return f"{minutes}:{seconds:02}"


class ExtractMonitor(Widget):
    """Live dashboard for a running extraction."""

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self.state = "idle"         # idle | running | paused | done | error
        self.message: Text | None = None
        self.progress = None        # extractor.Progress
        self.archive_total = 0
        self.started = 0.0
        self.started_bytes = 0
        self.rate = 0.0
        self.recent: list[str] = []

    # ── state changes ──

    def begin(self, archive_total: int, already_done: int = 0):
        self.state = "running"
        self.message = None
        self.progress = None
        self.archive_total = archive_total
        self.started = time.monotonic()
        self.started_bytes = already_done
        self.rate = 0.0
        self.recent = []
        self.refresh(layout=True)

    def update_progress(self, progress):
        previous = self.progress
        self.progress = progress

        elapsed = time.monotonic() - self.started
        if elapsed > 0.25:
            self.rate = (progress.bytes_done - self.started_bytes) / elapsed

        if (
            previous is not None
            and previous.entry is not None
            and (progress.entry is None or progress.step != previous.step)
        ):
            name = previous.entry.name.rstrip("/").rpartition("/")[2]
            self.recent = ([name] + self.recent)[:4]

        self.refresh(layout=True)

    def finish(self, state: str, message: Text):
        self.state = state
        self.message = message
        self.refresh(layout=True)

    def reset(self, message: Text | None = None):
        self.state = "idle"
        self.progress = None
        self.message = message
        self.recent = []
        self.refresh(layout=True)

    # ── drawing ──

    def render(self) -> RenderResult:
        width = max(20, self.size.width)
        text = Text()

        if self.progress is None:
            if self.message is not None:
                return self.message
            text.append("Pick a mode, check the destination, and press ", style=MUTED)
            text.append("Start", style=f"bold {EMBER}")
            text.append(".", style=MUTED)
            return text

        p = self.progress
        ratio = p.bytes_done / p.bytes_total if p.bytes_total else 1.0

        headline = {
            "running": ("EXTRACTING", EMBER),
            "paused": ("PAUSED", AMBER),
            "done": ("COMPLETE", MINT),
            "error": ("STOPPED", ROSE),
        }.get(self.state, ("IDLE", MUTED))

        if p.phase == "truncating" and self.state == "running":
            headline = ("RELEASING", LILAC)
        elif p.mode == "verify" and self.state == "running":
            headline = ("VERIFYING", LILAC)

        head = Text(headline[0], style=f"bold {headline[1]}")
        head.append(f"  ·  step {p.step} / {p.total}", style=MUTED)
        pct = Text(f"{ratio:.1%}", style=f"bold {TEXT}")
        head.append(" " * max(1, width - len(head) - len(pct)))
        head.append_text(pct)
        text.append_text(head)
        text.append("\n")

        finished = "all entries checked" if p.mode == "verify" else "all entries written"
        current = p.entry.name if p.entry is not None else finished
        if len(current) > width:
            current = "…" + current[-(width - 1):]
        text.append(current, style=TEXT if p.entry else MINT)
        text.append("\n")

        bar_end = MINT if self.state == "done" else EMBER
        text.append_text(meter(ratio, width, LILAC, bar_end, char="━"))
        text.append("\n")

        stats = Text()
        stats.append(format_size(p.bytes_done), style=f"bold {TEXT}")
        stats.append(f" of {format_size(p.bytes_total)}", style=MUTED)
        if self.state == "running" and self.rate > 0:
            stats.append(f"      {format_size(int(self.rate))}/s", style=MUTED)
            left = (p.bytes_total - p.bytes_done) / self.rate
            stats.append(f"      ~{_duration(left)} left", style=MUTED)
        text.append_text(stats)
        text.append("\n\n")

        label_width = 18

        if p.mode == "in-place":
            share = p.archive_size / self.archive_total if self.archive_total else 0
            text.append("ARCHIVE ON DISK".ljust(label_width), style=f"bold {MUTED}")
            bar_width = max(8, width - label_width - 24)
            text.append_text(meter(share, bar_width, ROSE, EMBER, char="━"))
            text.append(f"  {format_size(p.archive_size)}", style=TEXT)
            text.append("\n")

        text.append("FREE SPACE".ljust(label_width), style=f"bold {MUTED}")
        text.append(format_size(p.free), style=TEXT)

        if self.recent:
            text.append("\n\n")
            text.append("RECENT".ljust(label_width), style=f"bold {MUTED}")
            room = width - label_width
            for name in self.recent:
                cell = f"✔ {name}   "
                if len(cell) > room:
                    break
                room -= len(cell)
                text.append("✔ ", style=MINT)
                text.append(name + "   ", style=MUTED)

        if self.message is not None:
            text.append("\n\n")
            text.append_text(self.message)

        return text

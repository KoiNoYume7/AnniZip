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

from pathlib import Path

from textual.app import ComposeResult
from textual.screen import ModalScreen
from textual.containers import Vertical, Horizontal
from textual.widgets import Static, Input, Button


class OpenArchiveScreen(ModalScreen[Path | None]):

    BINDINGS = [
        ("escape", "cancel", "Cancel"),
    ]

    def compose(self) -> ComposeResult:
        with Vertical(classes="dialog", id="open-dialog"):
            yield Static(
                "Open an archive",
                classes="dialog-title",
            )

            yield Static(
                "Paste or type the path to a .zip file. "
                "Nothing is modified — AnniZip only reads it.",
                classes="muted",
            )

            yield Input(
                placeholder=r"C:\Downloads\archive.zip",
                id="archive-path",
            )

            yield Static(
                "",
                id="path-error",
                classes="error-text",
            )

            with Horizontal(classes="dialog-buttons"):
                yield Button(
                    "Cancel",
                    id="cancel",
                )
                yield Button(
                    "Open archive",
                    id="open",
                    variant="primary",
                )

    def on_mount(self):
        dialog = self.query_one("#open-dialog")
        dialog.border_title = "◈ open"
        dialog.border_subtitle = "esc to cancel"
        self.query_one("#archive-path", Input).focus()

    def submit_path(self):
        raw = self.query_one(
            "#archive-path", Input
        ).value.strip().strip('"')

        if not raw:
            self.query_one("#path-error", Static).update(
                "Enter an archive path."
            )
            return

        path = Path(raw).expanduser()

        if not path.is_file():
            self.query_one("#path-error", Static).update(
                "Archive not found."
            )
            return

        self.dismiss(path.resolve())

    def on_input_submitted(self, event: Input.Submitted):
        self.submit_path()

    def on_button_pressed(self, event: Button.Pressed):
        if event.button.id == "open":
            self.submit_path()
        elif event.button.id == "cancel":
            self.dismiss(None)

    def action_cancel(self):
        self.dismiss(None)


class ErrorScreen(ModalScreen[None]):

    BINDINGS = [
        ("escape", "close", "Close"),
    ]

    def __init__(self, message: str):
        super().__init__()
        self.message = message

    def compose(self) -> ComposeResult:
        with Vertical(classes="dialog -error", id="error-dialog"):
            yield Static(
                "Something went wrong",
                classes="dialog-title error-text",
            )

            yield Static(
                self.message,
                markup=False,
            )

            with Horizontal(classes="dialog-buttons"):
                yield Button(
                    "Close",
                    id="close",
                    variant="error",
                )

    def on_mount(self):
        dialog = self.query_one("#error-dialog")
        dialog.border_title = "✕ engine error"
        dialog.border_subtitle = "esc to close"

    def on_button_pressed(self, event: Button.Pressed):
        self.dismiss(None)

    def action_close(self):
        self.dismiss(None)

class ConsumeScreen(ModalScreen[bool]):
    """Last stop before an in-place extraction consumes the archive."""

    BINDINGS = [
        ("escape", "cancel", "Cancel"),
    ]

    def __init__(self, archive: Path, destination: Path, entries: int):
        super().__init__()
        self.archive = archive
        self.destination = destination
        self.entries = entries

    def compose(self) -> ComposeResult:
        from rich.text import Text

        from .widgets import FAINT, MUTED, ROSE, TEXT

        body = Text()
        body.append("AnniZip will extract ", style=MUTED)
        body.append(f"{self.entries:,} entries", style=f"bold {TEXT}")
        body.append(" from\n", style=MUTED)
        body.append(f"  {self.archive}\n", style=TEXT)
        body.append("into\n", style=MUTED)
        body.append(f"  {self.destination}\n\n", style=TEXT)
        body.append(
            "Each file's bytes are released from the archive as soon as "
            "the file is verified on disk. ",
            style=MUTED,
        )
        body.append(
            "When it finishes, the archive is gone.",
            style=f"bold {ROSE}",
        )
        body.append("\n\n")
        body.append(
            "Interruptions are safe: a journal next to the archive "
            "lets you resume from the exact step.",
            style=FAINT,
        )

        with Vertical(classes="dialog -error", id="consume-dialog"):
            yield Static("Consume this archive?", classes="dialog-title")
            yield Static(body)

            with Horizontal(classes="dialog-buttons"):
                yield Button("Keep archive", id="cancel")
                yield Button(
                    "Consume & extract",
                    id="consume",
                    variant="error",
                )

    def on_mount(self):
        dialog = self.query_one("#consume-dialog")
        dialog.border_title = "▲ in-place extraction"
        dialog.border_subtitle = "esc to cancel"
        self.query_one("#cancel", Button).focus()

    def on_button_pressed(self, event: Button.Pressed):
        self.dismiss(event.button.id == "consume")

    def action_cancel(self):
        self.dismiss(False)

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
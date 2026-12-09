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
import shutil
import sys
import threading
import zipfile
from pathlib import Path

from . import __copyright__, __license__, __version__
from . import extractor
from .inspector import inspect_archive
from .fsinfo import volume_info
from .planner import create_plan
from .units import GIB, format_size


def print_header():
    print()
    print(f"AnniZip v{__version__}  ·  {__copyright__}")
    print("=" * 55)


def command_test(args):
    archive = inspect_archive(args.archive, args.encoding)

    print(f"Verifying {archive.path.name} ({len(archive.entries)} entries)")
    line = ProgressLine()
    try:
        result = run_cancellable(
            extractor.verify_archive, archive, progress=line,
        )
    finally:
        line.close()

    rate = result.bytes_checked / result.seconds if result.seconds else 0
    print(f"Checked {result.entries} entries "
          f"({format_size(result.bytes_checked)}) in {result.seconds:.1f} s "
          f"({format_size(int(rate))}/s)")

    if result.ok:
        print("OK: every entry decompresses and matches its CRC-32.")
        return 0

    print(f"\nDAMAGED: {len(result.damaged)} entries", file=sys.stderr)
    for name, reason in result.damaged:
        print(f"  {name}\n      {reason}", file=sys.stderr)
    return 3


def command_inspect(args):
    archive = inspect_archive(args.archive, args.encoding)

    print_header()
    print(f"Archive:       {archive.path.name}")
    print(f"Archive size:  {format_size(archive.archive_size)}")
    print(f"Packed size:   {format_size(archive.compressed_size)}")
    print(f"Unpacked size: {format_size(archive.extracted_size)}")
    print(f"Files:         {archive.file_count}")
    print(f"Directories:   {archive.directory_count}")

    if archive.extracted_size:
        savings = (
            1 - archive.compressed_size / archive.extracted_size
        ) * 100

        print(f"Compression:   {savings:.2f}% saved")

    print("\nLargest files")
    print("-" * 55)

    files = sorted(
        (e for e in archive.entries if not e.is_directory),
        key=lambda entry: entry.size,
        reverse=True,
    )

    for entry in files[:args.top]:
        print(f"{format_size(entry.size):>12}  {entry.name}")

    print("\nMetadata inspection complete.")
    return 0


def command_plan(args):
    archive = inspect_archive(args.archive, args.encoding)
    volume = volume_info(archive.path.parent)

    plan = create_plan(
        archive,
        free_space=(
            int(args.free * GIB)
            if args.free is not None
            else None
        ),
        safety_margin=int(args.reserve * GIB),
        cluster_size=volume.cluster_size,
    )

    print_header()
    print(f"Archive:       {archive.path.name}")
    print(f"Drive:         {volume.root} ({volume.fs_type}, "
          f"{format_size(volume.cluster_size)} clusters"
          f"{', network' if volume.remote else ''})")
    print(f"Entries:       {len(plan.steps)}")
    print(f"Initial free:  {format_size(plan.initial_free)}")
    print(f"Minimum free:  {format_size(plan.minimum_free)}")
    print(f"Final free:    {format_size(plan.final_free)}")
    print(f"Safety margin: {format_size(plan.safety_margin)}")

    if args.verbose:
        print("\nExtraction sequence")
        print("-" * 55)

        for step in plan.steps:
            print(
                f"[{step.index}/{len(plan.steps)}] "
                f"{step.entry.name}"
            )
            print(
                f"  Extract:   {format_size(step.entry.size)}\n"
                f"  Reclaim:   {format_size(step.reclaimed)}\n"
                f"  Low point: {format_size(step.free_during)}\n"
                f"  Remaining: {format_size(step.free_after)}"
            )

    if plan.critical_step:
        step = plan.critical_step

        print("\nCritical extraction step")
        print("-" * 55)
        print(f"Step:      {step.index}/{len(plan.steps)}")
        print(f"File:      {step.entry.name}")
        print(f"Size:      {format_size(step.entry.size)}")
        print(f"Free:      {format_size(step.free_before)}")
        print(f"Low point: {format_size(step.free_during)}")

    print("\nResult")
    print("-" * 55)

    if plan.feasible:
        print("PASS: Estimated storage requirements satisfied.")
    else:
        print("FAIL: Insufficient working space.")
        print(
            "Additional space required: "
            f"{format_size(plan.additional_space_required)}"
        )

    print("\nSimulation only. No files modified.")

    return 0 if plan.feasible else 2


def nonnegative_number(value):
    number = float(value)

    if not math.isfinite(number) or number < 0:
        raise argparse.ArgumentTypeError(
            "Expected a finite non-negative number"
        )

    return number


# ── Extraction ───────────────────────────────────────


class ProgressLine:
    """A single self-rewriting status line on stderr."""

    def __init__(self, stream=sys.stderr):
        self.stream = stream
        self.live = stream.isatty()

    def __call__(self, progress: extractor.Progress):
        if not self.live or progress.phase == "finished":
            return

        width = shutil.get_terminal_size((80, 20)).columns
        ratio = (
            progress.bytes_done / progress.bytes_total
            if progress.bytes_total else 1.0
        )
        bar_width = 24
        filled = round(ratio * bar_width)
        bar = "#" * filled + "-" * (bar_width - filled)

        label = {"truncating": "release", "verifying": "verify "}.get(progress.phase, "extract")
        name = progress.entry.name if progress.entry else ""
        head = (
            f"[{bar}] {ratio:6.1%}  {progress.step}/{progress.total}  "
            f"{label} "
        )
        room = max(0, width - len(head) - 1)
        if len(name) > room:
            name = "..." + name[-(room - 1):] if room > 1 else ""

        self.stream.write("\r" + (head + name).ljust(width - 1))
        self.stream.flush()

    def close(self):
        if self.live:
            self.stream.write("\r" + " " * (shutil.get_terminal_size().columns - 1) + "\r")
            self.stream.flush()


def run_cancellable(task, *args, **kwargs):
    """Run ``task`` in a thread so Ctrl+C becomes a clean cancel."""

    cancel = threading.Event()
    outcome = {}

    def target():
        try:
            outcome["result"] = task(*args, cancel=cancel, **kwargs)
        except BaseException as error:  # handed back to the main thread
            outcome["error"] = error

    worker = threading.Thread(target=target, daemon=True)
    worker.start()

    try:
        while worker.is_alive():
            worker.join(0.2)
    except KeyboardInterrupt:
        cancel.set()
        print("\nStopping at the next safe point...", file=sys.stderr)
        worker.join()

    if "error" in outcome:
        raise outcome["error"]

    return outcome["result"]


def report(result: extractor.ExtractionResult):
    rate = result.bytes_written / result.seconds if result.seconds else 0

    print()
    print(f"Extracted {result.entries} entries "
          f"({format_size(result.bytes_written)}) to {result.destination}")
    print(f"Time:      {result.seconds:.1f} s  ({format_size(int(rate))}/s)")
    if result.archive_removed:
        print("Archive:   consumed and removed")


def confirm_in_place(archive, destination, plan) -> bool:
    print_header()
    print("IN-PLACE EXTRACTION")
    print("-" * 55)
    print(f"Archive:       {archive.path}")
    print(f"Destination:   {destination}")
    print(f"Entries:       {len(plan.steps)}")
    print(f"Lowest free:   {format_size(plan.minimum_free)}")
    print()
    print("The archive is consumed while it is extracted: each file's")
    print("bytes are released as soon as the file is safely on disk.")
    print("When this finishes, the archive no longer exists.")
    print()
    print("If interrupted, nothing is lost. Run:")
    print(f"    annizip resume \"{archive.path}\"")
    print()

    try:
        answer = input("Type 'consume' to continue: ")
    except EOFError:
        return False

    return answer.strip().lower() == "consume"


def command_extract(args):
    # A partly consumed archive has no central directory any more,
    # so look for its journal before trying to inspect it.
    source = Path(args.archive).expanduser().resolve()
    if extractor.journal_path_for(source).exists():
        print(
            "An interrupted in-place extraction exists for this archive.\n"
            f"Continue it with:  annizip resume \"{source}\"",
            file=sys.stderr,
        )
        return 1

    archive = inspect_archive(source, args.encoding)
    destination = Path(
        args.output or extractor.default_destination(archive.path)
    ).resolve()
    reserve = int(args.reserve * GIB)

    if not args.in_place:
        print(f"Extracting {archive.path.name} -> {destination}")
        line = ProgressLine()
        try:
            result = run_cancellable(
                extractor.extract_copy, archive, destination,
                reserve=reserve, progress=line,
            )
        finally:
            line.close()
        report(result)
        return 0

    volume = extractor.check_destination(
        archive.entries, destination, in_place=True,
    )
    plan = create_plan(
        archive,
        free_space=extractor.free_space(destination),
        safety_margin=reserve,
        cluster_size=volume.cluster_size,
    )

    if not args.yes and not confirm_in_place(archive, destination, plan):
        print("Cancelled. Nothing was changed.")
        return 1

    journal = extractor.start_in_place(archive, destination, reserve=reserve)
    return run_resume(journal)


def run_resume(journal):
    print(
        f"Consuming {journal.archive.name} -> {journal.destination}"
        f"  (step {journal.completed + 1}/{journal.total})"
    )
    line = ProgressLine()

    try:
        result = run_cancellable(extractor.resume, journal, progress=line)
    except extractor.ExtractionCancelled:
        line.close()
        print(
            "Paused safely. Continue with:\n"
            f"    annizip resume \"{journal.archive}\"",
            file=sys.stderr,
        )
        return 130
    finally:
        line.close()

    report(result)
    return 0


def command_resume(args):
    target = Path(args.target).expanduser().resolve()

    if target.name.endswith(extractor.JOURNAL_SUFFIX):
        journal_path = target
    else:
        journal_path = extractor.journal_path_for(target)

    if not journal_path.exists():
        print(f"No interrupted extraction found for {target}", file=sys.stderr)
        return 1

    return run_resume(extractor.Journal.load(journal_path))


def command_tui(args):
    from pathlib import Path
    from .tui.app import AnniZipApp

    path = Path(args.archive) if args.archive else None

    AnniZipApp(path).run()

    return 0


def main():
    parser = argparse.ArgumentParser(
        prog="annizip",
        description="Storage-efficient archive utility",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )

    parser.add_argument(
        "--version",
        action="version",
        version=(
            f"AnniZip {__version__}\n"
            f"{__copyright__}\n"
            f"License {__license__}: <https://www.gnu.org/licenses/gpl-3.0.html>\n"
            "This is free software: you are free to change and redistribute it.\n"
            "There is NO WARRANTY, to the extent permitted by law."
        ),
    )

    commands = parser.add_subparsers(
        dest="command",
        required=False,
    )

    parser.set_defaults(
        handler=command_tui,
        archive=None,
    )

    tui = commands.add_parser(
        "tui",
        help="Launch the interactive terminal interface",
    )

    tui.add_argument(
        "archive",
        nargs="?",
    )

    tui.set_defaults(handler=command_tui)

    inspect = commands.add_parser(
        "inspect",
        help="Inspect archive metadata",
    )
    inspect.add_argument("archive")
    inspect.add_argument("--top", type=int, default=10)
    inspect.set_defaults(handler=command_inspect)

    plan = commands.add_parser(
        "plan",
        help="Simulate in-place extraction",
    )
    plan.add_argument("archive")
    plan.add_argument(
        "--reserve",
        type=nonnegative_number,
        default=5,
        help="Minimum free space to preserve in GiB",
    )
    plan.add_argument(
        "--free",
        type=nonnegative_number,
        help="Override available disk space in GiB",
    )
    plan.add_argument(
        "-v",
        "--verbose",
        action="store_true",
    )
    plan.set_defaults(handler=command_plan)

    extract = commands.add_parser(
        "extract",
        help="Extract an archive (copy, or in-place to save space)",
    )
    extract.add_argument("archive")
    extract.add_argument(
        "-o", "--output",
        help="Destination folder (default: next to the archive)",
    )
    extract.add_argument(
        "--in-place",
        action="store_true",
        help="Consume the archive while extracting it",
    )
    extract.add_argument(
        "--reserve",
        type=nonnegative_number,
        default=5,
        help="Minimum free space to preserve in GiB",
    )
    extract.add_argument(
        "-y", "--yes",
        action="store_true",
        help="Skip the in-place confirmation prompt",
    )
    extract.set_defaults(handler=command_extract)

    resume = commands.add_parser(
        "resume",
        help="Continue an interrupted in-place extraction",
    )
    resume.add_argument(
        "target",
        help="The archive, or its .annizip-journal file",
    )
    resume.set_defaults(handler=command_resume)

    test = commands.add_parser(
        "test",
        help="Check every entry's CRC without extracting anything",
    )
    test.add_argument("archive")
    test.set_defaults(handler=command_test)

    for command in (inspect, plan, extract, test):
        command.add_argument(
            "--encoding",
            help="Code page for file names in old archives without the "
                 "UTF-8 flag, e.g. shift_jis or cp866 (default: cp437)",
        )

    args = parser.parse_args()

    # Archive member names can hold any character; never crash on a
    # console code page that cannot show one.
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(errors="replace")

    try:
        return args.handler(args)
    except (
        OSError,
        ValueError,
        zipfile.BadZipFile,
        extractor.ExtractionError,
    ) as error:
        print(f"AnniZip error: {error}", file=sys.stderr)
        return 1
import argparse
import math
import sys
import zipfile

from . import __version__
from .inspector import inspect_archive
from .planner import create_plan, GIB


def format_size(size: int) -> str:
    return f"{size / GIB:,.2f} GiB"


def print_header():
    print()
    print(f"AnniZip v{__version__}")
    print("=" * 55)


def command_inspect(args):
    archive = inspect_archive(args.archive)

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
    archive = inspect_archive(args.archive)

    plan = create_plan(
        archive,
        free_space=(
            int(args.free * GIB)
            if args.free is not None
            else None
        ),
        safety_margin=int(args.reserve * GIB),
    )

    print_header()
    print(f"Archive:       {archive.path.name}")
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
    )

    parser.add_argument(
        "--version",
        action="version",
        version=f"AnniZip {__version__}",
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

    args = parser.parse_args()

    try:
        return args.handler(args)
    except (OSError, ValueError, zipfile.BadZipFile) as error:
        print(f"AnniZip error: {error}", file=sys.stderr)
        return 1
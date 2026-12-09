# AnniZip

A storage-efficient archive extraction utility designed
for systems with limited available disk space.

## Objective

Extract archives without requiring enough storage
to hold both the complete archive and its extracted
contents simultaneously.

## How in-place extraction works

ZIP entries are extracted from the **end** of the archive
towards the start. As soon as an entry is written, verified
(size + CRC-32) and flushed to disk, the archive is truncated
to that entry's local header, so its bytes go straight back
to the file system. Peak usage is roughly one entry, not the
whole unpacked size.

Every step is recorded in a journal
(`<archive>.annizip-journal`, plain JSON) next to the archive.
The first truncation removes the central directory, so the
journal also keeps the full entry table. Each step runs in a
fixed order:

1. stream the entry to `<file>.annizip-partial`, verify it,
   fsync, and atomically rename it into place;
2. truncate the archive and fsync;
3. mark the step complete in the journal.

A crash, power cut or Ctrl+C can only land between those
points. The archive's length on disk tells AnniZip which
one, and `annizip resume` continues from exactly there.
Interrupted archives also open straight into resume mode
in the TUI.

## Features

- ZIP and ZIP64 metadata inspection, with path validation
- Archive statistics
- Reverse-order extraction planning and disk space simulation
- **Copy extraction**: the archive is opened read-only
- **In-place extraction**: the archive is consumed as it goes,
  with a crash-safe journal, pause and resume
- Configurable safety reserve, checked before every step
- Terminal UI built with [Textual](https://textual.textualize.io)

## Installation

pip install -e ".[dev]"

## Usage

```
annizip                          launch the TUI
annizip tui archive.zip          open an archive in the TUI

annizip inspect archive.zip
annizip plan archive.zip --reserve 5
annizip plan archive.zip --free 80 --verbose

annizip extract archive.zip                     copy into ./archive/
annizip extract archive.zip -o D:\out           copy elsewhere
annizip extract archive.zip --in-place          consume while extracting
annizip resume archive.zip                      continue after an interruption
```

In-place extraction asks you to type `consume` before it
starts (`-y` skips that). It requires the destination to be
on the same drive as the archive; otherwise it would save
no space.

### TUI keys

| Key      | Action             |
|----------|--------------------|
| `1`–`5`  | Switch view        |
| `ctrl+o` | Open archive       |
| `ctrl+r` | Refresh            |
| `ctrl+l` | Engine logs        |
| `ctrl+q` | Quit (pauses a running extraction safely first) |

## Project layout

```
src/annizip/
    inspector.py   ZIP metadata and path validation
    planner.py     space simulation
    extractor.py   copy + journaled in-place extraction
    cli.py         command-line interface
    tui/           Textual interface (app, screens, widgets, theme.tcss)
tests/             pytest suite
```

## Testing

python -m pytest -v

The extractor tests inject crashes at every phase of a step,
including the window between truncation and the journal
update, then resume and compare every byte.

## Safety

- Copy mode never writes to the archive.
- In-place mode never truncates before the extracted file has
  been verified and flushed to disk.
- Existing files in the destination are never overwritten.
- Encrypted entries, unsafe paths, overlapping entries and
  unsupported compression are rejected before anything starts.

## Roadmap

See [ROADMAP.md](ROADMAP.md) for the plan to v1.0.

## License

Copyright (C) 2026 KoiNoYume7

AnniZip is free software: you can redistribute it and/or modify it
under the terms of the GNU General Public License as published by the
Free Software Foundation, either version 3 of the License, or (at your
option) any later version. See [LICENSE](LICENSE).

Every source file carries this copyright notice, and
`tests/test_license_headers.py` fails if one is missing. When adding a
file, copy the header from any existing one.

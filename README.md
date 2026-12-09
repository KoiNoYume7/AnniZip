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
3. note the progress in the journal (at most once a second,
   and always on pause).

A crash, power cut or Ctrl+C can only land between those
points. The archive's length on disk tells AnniZip which
one, so the journal may lag behind: on resume, every file
whose bytes are already gone is checked against its CRC,
and AnniZip continues from exactly where the archive is.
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
- **Verify** (`annizip test`, or the TUI button): check every CRC
  without writing anything
- Cluster-aware planning: a 1-byte file still costs a whole cluster
- Legacy file-name code pages (`--encoding shift_jis`) and the
  Info-ZIP Unicode Path field
- Windows long paths (over 260 characters)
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
annizip test archive.zip                        verify every CRC, write nothing

annizip inspect old.zip --encoding cp866        names from a legacy code page
```

`annizip test` exits with 0 when the archive is healthy and 3 when
any entry is damaged.

In-place extraction asks you to type `consume` before it
starts (`-y` skips that). It requires the destination to be
on the same drive as the archive; otherwise it would save
no space. In-place is refused on network drives (their
flush guarantees can't be trusted) and on FAT drives.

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
    planner.py     space simulation (cluster-aware)
    extractor.py   copy, journaled in-place extraction, verify
    fsinfo.py      drive type, file system and cluster size
    locking.py     one process per archive
    cli.py         command-line interface
    tui/           Textual interface (app, screens, widgets, theme.tcss)
tests/             pytest suite
```

## Testing

```
python -m pip install -e ".[dev]"
python -m pytest -q                  everyday run
python -m pytest -q --run-slow       plus ZIP64 at scale (needs ~10 GiB)
```

- **Kill tests** run an in-place extraction in a child process,
  hard-kill it at a random moment, resume and compare every byte.
  `ANNIZIP_KILL_RUNS=50` runs more of them.
- **Property tests** (Hypothesis) pick random archives and crash
  points, including the window between truncation and the
  journal update. `HYPOTHESIS_PROFILE=ci` runs many more examples.
- **Fuzz tests** mutate archives byte by byte: AnniZip must fail
  with a clean error and never write outside the destination.
- CI runs on Windows, Linux and macOS with Python 3.11-3.13, and
  nightly with the slow tests and long campaigns.

## Safety

- Copy mode never writes to the archive.
- In-place mode never truncates before the extracted file has
  been verified and flushed to disk.
- Existing files in the destination are never overwritten.
- Encrypted entries, unsafe paths, overlapping entries and
  unsupported compression are rejected before anything starts.
  Both the stored name and any Unicode Path name are checked.
- Every local header must belong to its entry.
- Only one AnniZip process can work on an archive at a time
  (`archive.zip.annizip-lock`).
- Resume refuses a different file with the same name (the
  journal holds a fingerprint of the archive's first bytes)
  and a journal that was edited or damaged (checksum).
- A full disk stops the run cleanly; free space and resume.
- Unix permissions are restored without setuid, setgid or
  sticky bits. Symlinks are rejected.

### Journal compatibility

A journal records the version that wrote it. AnniZip resumes
journals from its own version and every older one it knows
(currently versions 1 and 2), and refuses newer ones rather
than guess. Finish an extraction with the AnniZip that
started it, or a newer one.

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

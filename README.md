# AnniZip

A storage-efficient archive extraction utility designed
for systems with limited available disk space.

## Objective

Extract archives without requiring enough storage
to hold both the complete archive and its extracted
contents simultaneously.

## Current features

- ZIP and ZIP64 metadata inspection
- Archive statistics
- Reverse-order extraction planning
- Disk space simulation
- Preliminary archive path validation
- Configurable safety margins

## Installation

pip install -e ".[dev]"

## Project layout

```
src/annizip/    package source (imported as annizip)
tests/          pytest suite
```

## Usage

annizip inspect archive.zip
annizip plan archive.zip
annizip plan archive.zip --reserve 5
annizip plan archive.zip --free 80 --verbose

## Testing

python -m pytest -v

## Safety

Version 0.1 is strictly read-only.

In-place extraction is not yet implemented.
Future in-place extraction will modify the source
archive and require persistent recovery metadata.
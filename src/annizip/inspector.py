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

import re
import stat
import struct
import zipfile
import zlib
from pathlib import Path

from .models import ArchiveEntry, ArchiveInfo


SUPPORTED_METHODS = {
    zipfile.ZIP_STORED,
    zipfile.ZIP_DEFLATED,
    zipfile.ZIP_BZIP2,
    zipfile.ZIP_LZMA,
}

WINDOWS_RESERVED = re.compile(
    r"^(CON|PRN|AUX|NUL|COM[1-9¹²³]|LPT[1-9¹²³])(?:\.|$)",
    re.IGNORECASE,
)


def validate_name(name: str) -> str:
    normalized = name.replace("\\", "/")

    if normalized.startswith("/"):
        raise ValueError(f"Absolute archive path: {name}")

    parts = normalized.rstrip("/").split("/")

    for part in parts:
        if part in ("", ".", ".."):
            raise ValueError(f"Unsafe archive path: {name}")

        if any(c in part for c in '<>:"|?*'):
            raise ValueError(f"Invalid Windows path: {name}")

        if any(ord(c) < 32 for c in part):
            raise ValueError(f"Invalid path character: {name}")

        if part.endswith((" ", ".")):
            raise ValueError(f"Ambiguous Windows path: {name}")

        if WINDOWS_RESERVED.match(part):
            raise ValueError(f"Reserved Windows path: {name}")

    return "/".join(parts).casefold()


class InvalidArchive(zipfile.BadZipFile, ValueError):
    """The file is not a ZIP archive AnniZip can safely read.

    A ``BadZipFile`` for code that expects the stdlib error, and a
    ``ValueError`` like every other rejection from this module.
    """


# Anything the stdlib parser can throw at a damaged or hostile file.
# All of them become one clean InvalidArchive for the caller.
PARSER_ERRORS = (
    zipfile.BadZipFile,
    zipfile.LargeZipFile,
    struct.error,
    EOFError,
    IndexError,
    KeyError,
    OverflowError,
    NotImplementedError,
    UnicodeError,
    TypeError,
)

UNICODE_PATH_EXTRA = 0x7075
UTF8_FLAG = 0x800


def raw_name(info: zipfile.ZipInfo, encoding: str | None) -> bytes:
    """The file name bytes as stored in the headers."""
    if info.flag_bits & UTF8_FLAG:
        return info.orig_filename.encode("utf-8")
    return info.orig_filename.encode(encoding or "cp437")


def unicode_path(info: zipfile.ZipInfo, encoding: str | None) -> str | None:
    """Decode the Info-ZIP Unicode Path extra field (0x7075).

    Python 3.13 applies it itself; 3.11 and 3.12 ignore it. The field
    only counts when its CRC matches the plain name it replaces.
    """

    extra = info.extra
    while len(extra) >= 4:
        kind, length = struct.unpack("<HH", extra[:4])
        data, extra = extra[4:4 + length], extra[4 + length:]

        if kind != UNICODE_PATH_EXTRA or len(data) < 5:
            continue

        version, name_crc = struct.unpack("<BL", data[:5])
        if version != 1:
            continue

        try:
            if name_crc != zlib.crc32(raw_name(info, encoding)):
                continue
        except UnicodeError:
            continue

        return data[5:].decode("utf-8")

    return None


def inspect_archive(
    path: str | Path,
    encoding: str | None = None,
) -> ArchiveInfo:
    """Read and validate an archive's metadata. Writes nothing.

    ``encoding`` decodes names in legacy archives that lack the UTF-8
    flag (for example ``"shift_jis"``); the ZIP default is cp437.
    """

    path = Path(path).expanduser().resolve()

    if not path.is_file():
        raise FileNotFoundError(path)

    try:
        return _inspect(path, encoding)
    except PARSER_ERRORS as error:
        raise InvalidArchive(f"Not a valid ZIP archive: {error}") from error


def _inspect(path: Path, encoding: str | None) -> ArchiveInfo:
    entries = []
    names = {}
    offsets = set()

    options = {"metadata_encoding": encoding} if encoding else {}

    with zipfile.ZipFile(path, "r", **options) as archive:
        for info in archive.infolist():
            # Validate the raw name AND the name that will actually be
            # written. They differ when a Unicode Path field is present
            # or when the raw name hides a NUL byte.
            validate_name(info.orig_filename)

            decoded = unicode_path(info, encoding)
            if decoded is not None:
                info.filename = decoded.replace("\\", "/")

            normalized = validate_name(info.filename)

            if normalized in names:
                raise ValueError(
                    f"Duplicate archive path: {info.filename}"
                )

            if info.header_offset in offsets:
                raise ValueError(
                    f"Duplicate header offset: {info.filename}"
                )

            if info.flag_bits & 1:
                raise ValueError(
                    f"Encrypted entry: {info.filename}"
                )

            if info.compress_type not in SUPPORTED_METHODS:
                raise ValueError(
                    f"Unsupported compression: "
                    f"{info.compress_type}"
                )

            mode = info.external_attr >> 16
            file_type = stat.S_IFMT(mode)

            if info.create_system == 3 and file_type not in (
                0,
                stat.S_IFREG,
                stat.S_IFDIR,
            ):
                raise ValueError(
                    f"Unsupported file type: {info.filename}"
                )

            if info.is_dir() and info.file_size:
                raise ValueError(
                    f"Non-empty directory: {info.filename}"
                )

            if (
                info.compress_type == zipfile.ZIP_STORED
                and info.compress_size != info.file_size
            ):
                raise InvalidArchive(
                    f"Stored entry with mismatched sizes: {info.filename}"
                )

            unix_mode = None
            if info.create_system == 3 and mode:
                unix_mode = stat.S_IMODE(mode)

            names[normalized] = info.is_dir()
            offsets.add(info.header_offset)

            entries.append(
                ArchiveEntry(
                    name=info.filename,
                    size=info.file_size,
                    compressed_size=info.compress_size,
                    offset=info.header_offset,
                    crc=info.CRC,
                    compression=info.compress_type,
                    flags=info.flag_bits,
                    is_directory=info.is_dir(),
                    modified=tuple(info.date_time),
                    mode=unix_mode,
                )
            )

    # Reject file/directory conflicts.
    for name in names:
        parts = name.split("/")

        for i in range(1, len(parts)):
            parent = "/".join(parts[:i])

            if parent in names and not names[parent]:
                raise ValueError(
                    f"File used as directory: {parent}"
                )

    return ArchiveInfo(
        path=path,
        archive_size=path.stat().st_size,
        entries=tuple(entries),
    )
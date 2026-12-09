import re
import stat
import zipfile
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


def inspect_archive(path: str | Path) -> ArchiveInfo:
    path = Path(path).expanduser().resolve()

    if not path.is_file():
        raise FileNotFoundError(path)

    entries = []
    names = {}
    offsets = set()

    with zipfile.ZipFile(path, "r") as archive:
        for info in archive.infolist():
            normalized = validate_name(info.orig_filename)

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
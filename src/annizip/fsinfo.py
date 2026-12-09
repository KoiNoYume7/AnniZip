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

"""What kind of drive is this?

In-place extraction leans on two guarantees from the file system:
``fsync`` really reaches the disk, and truncation really frees space.
Network shares can break the first and FAT32 cannot hold files of 4 GiB
or more, so AnniZip asks before it starts. Cluster size matters too: a
one-byte file still occupies a whole cluster, which the planner must
count.

Detection is best effort. When the platform gives no answer, the result
is ``unknown`` with a 4 KiB cluster, and nothing is refused on that basis.
"""

from __future__ import annotations

import os
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path


DEFAULT_CLUSTER = 4096
FAT32_MAX_FILE = 4 * 1024 ** 3 - 1

REMOTE_TYPES = {
    "nfs", "nfs4", "cifs", "smb", "smb2", "smb3", "smbfs", "afpfs",
    "webdav", "davfs", "fuse.sshfs", "sshfs", "9p", "afs", "ceph",
    "glusterfs", "fuse.rclone", "lustre",
}

FAT_TYPES = {"fat", "fat12", "fat16", "fat32", "vfat", "msdos", "msdosfs"}


@dataclass(frozen=True)
class VolumeInfo:
    root: str
    fs_type: str            # lower case: "ntfs", "ext4", "apfs", "fat32", … or "unknown"
    remote: bool
    cluster_size: int

    @property
    def is_fat(self) -> bool:
        return self.fs_type in FAT_TYPES

    @property
    def max_file_size(self) -> int | None:
        return FAT32_MAX_FILE if self.is_fat else None

    def in_place_problem(self) -> str | None:
        """Why in-place extraction is unsafe here, or None if it is fine."""

        if self.remote:
            return (
                f"{self.root} is a network drive. Network file systems do "
                f"not reliably honour fsync, so a crash could lose data "
                f"that was already released from the archive."
            )
        if self.is_fat:
            return (
                f"{self.root} is formatted {self.fs_type.upper()}, which has "
                f"no crash protection of its own and cannot hold files "
                f"of 4 GiB or more."
            )
        return None


def existing(path: Path) -> Path:
    """The closest existing ancestor (a destination may not exist yet)."""
    path = Path(path).resolve()
    while not path.exists() and path != path.parent:
        path = path.parent
    return path


def volume_info(path: Path) -> VolumeInfo:
    path = existing(path)

    try:
        if sys.platform == "win32":
            return _windows(path)
        if sys.platform == "darwin":
            return _mac(path)
        return _linux(path)
    except Exception:  # detection must never stop the user
        return VolumeInfo(str(path.anchor or path), "unknown", False, _posix_cluster(path))


def cluster_size(path: Path) -> int:
    return volume_info(path).cluster_size


# ── Windows ──────────────────────────────────────────


def _windows(path: Path) -> VolumeInfo:
    import ctypes
    from ctypes import wintypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

    buffer = ctypes.create_unicode_buffer(1024)
    if not kernel32.GetVolumePathNameW(str(path), buffer, len(buffer)):
        raise ctypes.WinError(ctypes.get_last_error())
    root = buffer.value

    DRIVE_REMOTE = 4
    remote = kernel32.GetDriveTypeW(root) == DRIVE_REMOTE

    fs_name = ctypes.create_unicode_buffer(64)
    serial = wintypes.DWORD()
    max_component = wintypes.DWORD()
    flags = wintypes.DWORD()
    ok = kernel32.GetVolumeInformationW(
        root, None, 0,
        ctypes.byref(serial), ctypes.byref(max_component), ctypes.byref(flags),
        fs_name, len(fs_name),
    )
    fs_type = fs_name.value.lower() if ok else "unknown"

    sectors = wintypes.DWORD()
    sector_bytes = wintypes.DWORD()
    free_clusters = wintypes.DWORD()
    total_clusters = wintypes.DWORD()
    if kernel32.GetDiskFreeSpaceW(
        root,
        ctypes.byref(sectors), ctypes.byref(sector_bytes),
        ctypes.byref(free_clusters), ctypes.byref(total_clusters),
    ):
        cluster = sectors.value * sector_bytes.value or DEFAULT_CLUSTER
    else:
        cluster = DEFAULT_CLUSTER

    return VolumeInfo(root, fs_type, remote, cluster)


# ── Linux ────────────────────────────────────────────


def _unescape_mount(field: str) -> str:
    # /proc/self/mounts escapes spaces and friends as octal: "\040".
    out, i = [], 0
    while i < len(field):
        if field[i] == "\\" and field[i + 1:i + 4].isdigit():
            out.append(chr(int(field[i + 1:i + 4], 8)))
            i += 4
        else:
            out.append(field[i])
            i += 1
    return "".join(out)


def _linux(path: Path) -> VolumeInfo:
    best = ("/", "unknown")
    target = str(path)

    with open("/proc/self/mounts", encoding="utf-8", errors="replace") as mounts:
        for line in mounts:
            parts = line.split()
            if len(parts) < 3:
                continue
            mount_point = _unescape_mount(parts[1])
            inside = target == mount_point or target.startswith(
                mount_point.rstrip("/") + "/"
            )
            if inside and len(mount_point) >= len(best[0]):
                best = (mount_point, parts[2].lower())

    root, fs_type = best
    return VolumeInfo(root, fs_type, fs_type in REMOTE_TYPES, _posix_cluster(path))


# ── macOS ────────────────────────────────────────────


def _mac(path: Path) -> VolumeInfo:
    output = subprocess.run(
        ["/sbin/mount"], capture_output=True, text=True, timeout=5, check=True,
    ).stdout

    best = ("/", "unknown", False)
    target = str(path)

    for line in output.splitlines():
        # "/dev/disk3s1s1 on / (apfs, sealed, local, read-only, journaled)"
        if " on " not in line or "(" not in line:
            continue
        mount_point = line.split(" on ", 1)[1].rsplit(" (", 1)[0]
        options = [o.strip() for o in line.rsplit("(", 1)[1].rstrip(")").split(",")]
        fs_type = options[0].lower() if options else "unknown"
        inside = target == mount_point or target.startswith(
            mount_point.rstrip("/") + "/"
        )
        if inside and len(mount_point) >= len(best[0]):
            remote = "local" not in options or fs_type in REMOTE_TYPES
            best = (mount_point, fs_type, remote)

    root, fs_type, remote = best
    return VolumeInfo(root, fs_type, remote, _posix_cluster(path))


def _posix_cluster(path: Path) -> int:
    try:
        stats = os.statvfs(path)
        return stats.f_frsize or stats.f_bsize or DEFAULT_CLUSTER
    except (AttributeError, OSError):
        return DEFAULT_CLUSTER

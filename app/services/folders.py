"""Folders mapped into the container (Docker/Unraid volume mappings) and saving files into them.

Uploads can be stored in a folder archive instead of the data volume: the file lands on the
user's own share (e.g. Unraid /mnt/user/Documents -> /app/documents) and is indexed from there.
"""

from __future__ import annotations

import os
import shutil
import uuid
from pathlib import Path

from app.config import settings as env

# Mount points that belong to the system or to DocRag itself, never offered as document folders.
_SKIP_PREFIXES = ("/proc", "/sys", "/dev", "/etc", "/run", "/tmp", "/usr", "/var", "/opt", "/bin", "/sbin",
                  "/lib", "/boot", "/root", "/home")


class FolderError(Exception):
    pass


def _unescape(p: str) -> str:
    # /proc/self/mountinfo escapes spaces, tabs, newlines and backslashes as octal
    return p.replace("\\040", " ").replace("\\011", "\t").replace("\\012", "\n").replace("\\134", "\\")


def mapped_folders(mountinfo: str = "/proc/self/mountinfo") -> list[dict]:
    """Directories mounted into the container (volume mappings), except DocRag's own data folder."""
    data_dir = str(Path(env.data_dir).resolve())
    out: dict[str, dict] = {}
    try:
        lines = Path(mountinfo).read_text().splitlines()
    except OSError:
        lines = []
    for line in lines:
        fields = line.split()
        if len(fields) < 6:
            continue
        point = _unescape(fields[4])
        opts = fields[5].split(",")
        if point == "/" or point.startswith(_SKIP_PREFIXES) or point == data_dir or point.startswith(data_dir + "/"):
            continue
        if not os.path.isdir(point):
            continue
        out[point] = {"path": point, "writable": "rw" in opts and os.access(point, os.W_OK)}
    return sorted(out.values(), key=lambda f: f["path"])


def is_writable(path: str) -> bool:
    return os.path.isdir(path) and os.access(path, os.W_OK)


def unique_target(folder: Path, name: str) -> Path:
    """`name` inside `folder`, or `name (2)`, `name (3)`, ... when it already exists."""
    safe = Path(name).name.strip() or "upload"
    target = folder / safe
    stem, suffix = Path(safe).stem, Path(safe).suffix
    n = 2
    while target.exists():
        target = folder / f"{stem} ({n}){suffix}"
        n += 1
    return target


def check_folder(path: str, subfolder: str = "") -> Path:
    """Validate a folder archive path (plus optional sub-folder) as a write target and create the sub-folder."""
    root = Path(path)
    if not root.is_absolute() or not root.is_dir():
        raise FolderError(f"Folder not found in the container: {path} (is the volume mapped?)")
    folder = root
    sub = subfolder.strip().strip("/")
    if sub:
        folder = (root / sub).resolve()
        if folder != root.resolve() and root.resolve() not in folder.parents:
            raise FolderError("Sub-folder must stay inside the archive folder")
    if not is_writable(str(folder if folder.exists() else root)):
        raise FolderError(f"{path} is read-only. Map it read/write (rw) in the Docker/Unraid template "
                          "to save files there.")
    folder.mkdir(parents=True, exist_ok=True)
    return folder


def move_into(src: Path, folder: Path, name: str) -> Path:
    """Move a file into `folder` under a free name; works across file systems."""
    target = unique_target(folder, name)
    tmp = folder / f".docrag-{uuid.uuid4().hex}.part"
    try:
        shutil.copyfile(src, tmp)
        os.replace(tmp, target)
    except OSError as exc:
        Path(tmp).unlink(missing_ok=True)
        raise FolderError(f"Cannot write to {folder}: {exc}") from None
    src.unlink(missing_ok=True)
    return target

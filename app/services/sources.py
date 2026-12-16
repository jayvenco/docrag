"""Document archives: a mounted folder (recommended) or a direct SMB share.

A sync lists the archive, adds new files, re-indexes changed ones (size/mtime)
and removes documents whose file disappeared. Files are read in place; nothing is
copied into the data volume.
"""

from __future__ import annotations

import logging
import os
import threading
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path

from app.database import SessionLocal
from app.models import Document, Source, utcnow
from app.services.extract import SUPPORTED_EXTENSIONS, kind_for
from app.services.ingest import enqueue
from app.services.vectorstore import Qdrant, VectorStoreError

log = logging.getLogger("docrag.sources")
MAX_FILES = 20000
SCHEDULES = {"manual": None, "hourly": timedelta(hours=1), "daily": timedelta(days=1), "weekly": timedelta(days=7)}
_sync_lock = threading.Lock()
_running: set[int] = set()


class SourceError(Exception):
    pass


@dataclass
class FileInfo:
    ref: str  # absolute path (folder) or UNC path (smb)
    rel: str  # path relative to the source root, shown as filename
    size: int
    mtime: float


def allowed_extensions(source: Source) -> tuple[str, ...]:
    if not source.extensions.strip():
        return SUPPORTED_EXTENSIONS
    wanted = {("." + e.strip().lstrip(".").lower()) for e in source.extensions.split(",") if e.strip()}
    return tuple(e for e in SUPPORTED_EXTENSIONS if e in wanted)


# Folder ----------------------------------------------------------------------
def list_folder(source: Source) -> list[FileInfo]:
    root = Path(source.path)
    if not root.is_absolute():
        raise SourceError("Folder path must be absolute, e.g. /app/archive")
    if not root.is_dir():
        raise SourceError(f"Folder not found in the container: {root} (is the volume mapped?)")
    exts = allowed_extensions(source)
    out: list[FileInfo] = []
    walker = os.walk(root) if source.recursive else [(str(root), [], os.listdir(root))]
    for dirpath, dirnames, filenames in walker:
        dirnames[:] = [d for d in dirnames if not d.startswith(".")]
        for name in filenames:
            if name.startswith(".") or not name.lower().endswith(exts):
                continue
            p = Path(dirpath) / name
            try:
                st = p.stat()
            except OSError:
                continue
            if not p.is_file():
                continue
            out.append(FileInfo(str(p), str(p.relative_to(root)), st.st_size, st.st_mtime))
            if len(out) >= MAX_FILES:
                return out
    return out


# SMB -------------------------------------------------------------------------
def _smb_root(source: Source) -> str:
    sub = source.path.strip().strip("/\\").replace("/", "\\")
    root = rf"\\{source.smb_host}\{source.smb_share}"
    return root + ("\\" + sub if sub else "")


def _smb_session(source: Source) -> None:
    import smbclient

    if not source.smb_host or not source.smb_share:
        raise SourceError("SMB host and share are required")
    try:
        smbclient.register_session(source.smb_host, username=source.smb_username or None,
                                   password=source.smb_password or None, connection_timeout=15)
    except Exception as exc:
        raise SourceError(f"Cannot connect to SMB server {source.smb_host}: {exc}") from None


def list_smb(source: Source) -> list[FileInfo]:
    import smbclient

    _smb_session(source)
    root = _smb_root(source)
    exts = allowed_extensions(source)
    out: list[FileInfo] = []

    def walk(path: str) -> None:
        try:
            entries = list(smbclient.scandir(path))
        except Exception as exc:
            raise SourceError(f"Cannot list {path}: {exc}") from None
        for e in entries:
            if e.name.startswith(".") or e.name in ("$RECYCLE.BIN", "System Volume Information"):
                continue
            if e.is_dir():
                if source.recursive:
                    walk(e.path)
            elif e.name.lower().endswith(exts):
                st = e.stat()
                out.append(FileInfo(e.path, e.path[len(root):].lstrip("\\").replace("\\", "/"), st.st_size,
                                    st.st_mtime))
            if len(out) >= MAX_FILES:
                return

    walk(root)
    return out


def smb_read(source: Source, ref: str) -> bytes:
    import smbclient

    _smb_session(source)
    try:
        with smbclient.open_file(ref, mode="rb") as fh:
            return fh.read()
    except Exception as exc:
        raise OSError(f"Cannot read {ref}: {exc}") from None


# Sync ------------------------------------------------------------------------
def test_source(source: Source) -> dict:
    files = list_folder(source) if source.kind == "folder" else list_smb(source)
    return {"ok": True, "files": len(files), "sample": [f.rel for f in files[:10]]}


def sync_source(source_id: int) -> dict:
    with _sync_lock:
        if source_id in _running:
            return {"status": "already running"}
        _running.add(source_id)
    try:
        return _sync(source_id)
    finally:
        with _sync_lock:
            _running.discard(source_id)


def _sync(source_id: int) -> dict:
    with SessionLocal() as db:
        source = db.get(Source, source_id)
        if source is None:
            raise SourceError("Source not found")
        try:
            files = list_folder(source) if source.kind == "folder" else list_smb(source)
        except SourceError as exc:
            source.last_status = f"Error: {exc}"
            source.last_sync_at = utcnow()
            db.commit()
            log.warning("sync of source %s failed: %s", source.name, exc)
            raise
        existing = {d.source_ref: d for d in db.query(Document).filter(Document.source_id == source.id).all()}
        seen, added, updated, removed = set(), [], [], []
        for f in files:
            seen.add(f.ref)
            doc = existing.get(f.ref)
            if doc is None:
                doc = Document(project_id=source.project_id, source_id=source.id, filename=f.rel,
                               kind=kind_for(f.rel) or "txt", size=f.size, source_ref=f.ref,
                               source_mtime=f.mtime, status="pending")
                db.add(doc)
                added.append(doc)
            elif doc.size != f.size or abs(doc.source_mtime - f.mtime) > 1 or doc.status == "error":
                doc.size, doc.source_mtime, doc.status = f.size, f.mtime, "pending"
                updated.append(doc)
        for ref, doc in existing.items():
            if ref not in seen:
                removed.append(doc.id)
                db.delete(doc)
        status = f"{len(files)} files: {len(added)} new, {len(updated)} changed, {len(removed)} removed"
        source.last_status = status
        source.last_sync_at = utcnow()
        db.commit()
        for doc in added:
            enqueue(doc.id, "full")
        for doc in updated:
            enqueue(doc.id, "sync")  # skips re-indexing when only the timestamp changed
    for did in removed:
        try:
            Qdrant().delete_by("document_id", did)
        except VectorStoreError:
            pass
    log.info("synced source %s: %s", source_id, status)
    return {"status": status, "files": len(files), "added": len(added), "updated": len(updated),
            "removed": len(removed)}


def due_sources() -> list[int]:
    now = utcnow()
    out = []
    with SessionLocal() as db:
        for s in db.query(Source).filter(Source.enabled.is_(True)).all():
            interval = SCHEDULES.get(s.schedule)
            if interval and (s.last_sync_at is None or now - s.last_sync_at >= interval):
                out.append(s.id)
    return out

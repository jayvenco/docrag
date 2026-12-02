"""Consistent backups (SQLite online backup API + vector export from Qdrant + uploads) and restore."""

from __future__ import annotations

import json
import logging
import re
import shutil
import sqlite3
import tempfile
import threading
import zipfile
from datetime import datetime
from pathlib import Path

from app import __version__
from app.config import settings as env
from app.database import SessionLocal, engine
from app.models import Document
from app.services import ingest, settings_store
from app.services.vectorstore import Qdrant, VectorStoreError

log = logging.getLogger("docrag.backup")
NAME_RE = re.compile(r"^docrag-(backup|prerestore|import)-\d{8}-\d{6}(-\d+)?\.zip$")
REQUIRED_TABLES = {"users", "projects", "documents", "chunks", "settings"}
_lock = threading.Lock()


class BackupError(Exception):
    pass


def _stamp() -> str:
    return datetime.now().strftime("%Y%m%d-%H%M%S")


def _unique(prefix: str) -> Path:
    base = env.backup_dir / f"docrag-{prefix}-{_stamp()}.zip"
    n = 1
    while base.exists():
        base = env.backup_dir / f"docrag-{prefix}-{_stamp()}-{n}.zip"
        n += 1
    return base


def safe_path(name: str) -> Path:
    if not NAME_RE.match(name):
        raise BackupError("Invalid backup name")
    p = env.backup_dir / name
    if not p.is_file():
        raise BackupError("Backup not found")
    return p


def create_backup(kind: str = "backup", include_uploads: bool | None = None) -> Path:
    if include_uploads is None:
        include_uploads = settings_store.get("backup_include_uploads")
    with _lock:
        dest = _unique(kind)
        with tempfile.TemporaryDirectory(dir=env.backup_dir) as tmp:
            tmpdir = Path(tmp)
            db_copy = tmpdir / "docrag.db"
            src = sqlite3.connect(env.db_path)
            dst = sqlite3.connect(db_copy)
            try:
                src.backup(dst)
            finally:
                dst.close()
                src.close()
            snap = tmpdir / "vectors.bin"
            has_vectors, vec_error, vec_count = False, "", 0
            try:
                vec_count = Qdrant().export_points(snap)
                has_vectors = vec_count > 0
            except (VectorStoreError, KeyError) as exc:
                vec_error = str(exc)
                log.warning("backup without vector data: %s", exc)
            manifest = {
                "app": "docrag", "version": __version__, "created": datetime.now().astimezone().isoformat(),
                "kind": kind, "has_vectors": has_vectors, "vector_count": vec_count, "vector_error": vec_error,
                "has_uploads": bool(include_uploads),
                "embedding_model": settings_store.get_state("index.embedding_model"),
                "vector_size": settings_store.get_state("index.vector_size"),
            }
            part = dest.with_suffix(".part")
            with zipfile.ZipFile(part, "w", compression=zipfile.ZIP_DEFLATED, allowZip64=True) as zf:
                zf.writestr("manifest.json", json.dumps(manifest, indent=2))
                zf.write(db_copy, "docrag.db")
                if has_vectors:
                    zf.write(snap, "vectors.bin")
                if include_uploads and env.uploads_dir.exists():
                    for f in env.uploads_dir.rglob("*"):
                        if f.is_file():
                            zf.write(f, "uploads/" + f.relative_to(env.uploads_dir).as_posix(),
                                     compress_type=zipfile.ZIP_STORED)
            part.rename(dest)
    log.info("backup created: %s", dest.name)
    prune()
    return dest


def prune() -> None:
    keep = settings_store.get("backup_keep")
    for prefix, n in (("backup", keep), ("prerestore", 2), ("import", 3)):
        files = sorted(env.backup_dir.glob(f"docrag-{prefix}-*.zip"), key=lambda p: p.stat().st_mtime, reverse=True)
        for old in files[n:]:
            old.unlink(missing_ok=True)
            log.info("pruned old backup %s", old.name)


def read_manifest(path: Path) -> dict:
    try:
        with zipfile.ZipFile(path) as zf:
            names = set(zf.namelist())
            if "docrag.db" not in names or "manifest.json" not in names:
                raise BackupError("Not a DocRag backup (manifest.json/docrag.db missing)")
            manifest = json.loads(zf.read("manifest.json"))
    except zipfile.BadZipFile:
        raise BackupError("File is not a valid zip archive") from None
    if manifest.get("app") != "docrag":
        raise BackupError("Not a DocRag backup")
    return manifest


def list_backups() -> list[dict]:
    out = []
    for p in sorted(env.backup_dir.glob("docrag-*.zip"), key=lambda p: p.stat().st_mtime, reverse=True):
        if not NAME_RE.match(p.name):
            continue
        try:
            m = read_manifest(p)
        except BackupError:
            m = {}
        out.append({"name": p.name, "size": p.stat().st_size, "created": m.get("created"),
                    "kind": p.name.split("-")[1], "version": m.get("version"), "has_vectors": m.get("has_vectors"),
                    "has_uploads": m.get("has_uploads")})
    return out


def import_backup(data_path: Path) -> Path:
    read_manifest(data_path)
    dest = _unique("import")
    shutil.move(str(data_path), dest)
    prune()
    return dest


def restore_backup(path: Path) -> dict:
    manifest = read_manifest(path)
    with tempfile.TemporaryDirectory(dir=env.backup_dir) as tmp:
        tmpdir = Path(tmp)
        with zipfile.ZipFile(path) as zf:
            zf.extract("docrag.db", tmpdir)
            has_snap = "vectors.bin" in zf.namelist()
            if has_snap:
                zf.extract("vectors.bin", tmpdir)
            upload_names = [n for n in zf.namelist() if n.startswith("uploads/") and not n.endswith("/")]
            for n in upload_names:
                if ".." in Path(n).parts:
                    raise BackupError("Unsafe path in backup")
            if upload_names:
                zf.extractall(tmpdir, members=upload_names)
        restored_db = tmpdir / "docrag.db"
        conn = sqlite3.connect(restored_db)
        try:
            if conn.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                raise BackupError("Database in backup failed the integrity check")
            tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            if not REQUIRED_TABLES <= tables:
                raise BackupError("Backup database is missing required tables")
        finally:
            conn.close()

        safety = create_backup("prerestore")
        ingest.stop_worker()
        try:
            with _lock:
                engine.dispose()
                src = sqlite3.connect(restored_db)
                dst = sqlite3.connect(env.db_path)
                try:
                    src.backup(dst)
                finally:
                    dst.close()
                    src.close()
                engine.dispose()
                if upload_names:
                    shutil.rmtree(env.uploads_dir, ignore_errors=True)
                    shutil.move(str(tmpdir / "uploads"), env.uploads_dir)
            vectors = "skipped"
            if has_snap:
                try:
                    n = Qdrant().import_points(tmpdir / "vectors.bin")
                    vectors = "restored"
                    log.info("restored %d vectors", n)
                except VectorStoreError as exc:
                    vectors = f"failed ({exc}); documents will be re-embedded"
            if vectors != "restored":
                with SessionLocal() as db:
                    db.query(Document).filter(Document.status == "indexed").update({Document.embedded: False})
                    db.commit()
        finally:
            ingest.start_worker()
    log.info("restored backup %s (vectors: %s)", path.name, vectors)
    return {"restored": path.name, "safety_copy": safety.name, "vectors": vectors,
            "backup_version": manifest.get("version")}


def backup_due() -> bool:
    if not settings_store.get("backup_enabled"):
        return False
    last = settings_store.get_state("backup.last_auto")
    if not last:
        return True
    try:
        elapsed = datetime.now() - datetime.fromisoformat(last)
    except ValueError:
        return True
    return elapsed.total_seconds() >= settings_store.get("backup_interval_days") * 86400


def run_scheduled_backup() -> None:
    create_backup("backup")
    settings_store.set_state("backup.last_auto", datetime.now().isoformat(timespec="seconds"))

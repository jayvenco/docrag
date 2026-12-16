"""Document archives (mounted folder or SMB share) attached to a project."""

from __future__ import annotations

import threading

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field, field_validator
from sqlalchemy.orm import Session

from app.database import get_db
from app.deps import api_principal
from app.models import Chunk, Document, Source
from app.routers.api_projects import project_or_404
from app.services import folders
from app.services import sources as svc
from app.services.settings_store import mask
from app.services.vectorstore import Qdrant, VectorStoreError

router = APIRouter(prefix="/api/v1", tags=["Sources"], dependencies=[Depends(api_principal)])


class SourceIn(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    kind: str = Field(pattern="^(folder|smb)$")
    path: str = Field("", max_length=1024)
    smb_host: str = Field("", max_length=255)
    smb_share: str = Field("", max_length=255)
    smb_username: str = Field("", max_length=255)
    smb_password: str = Field("", max_length=255)
    extensions: str = Field("", max_length=255)
    recursive: bool = True
    schedule: str = Field("daily", pattern="^(manual|hourly|daily|weekly)$")
    enabled: bool = True

    @field_validator("name", "path", "smb_host", "smb_share", "smb_username")
    @classmethod
    def _strip(cls, v: str) -> str:
        return v.strip()


class SourcePatch(BaseModel):
    name: str | None = Field(None, min_length=1, max_length=120)
    path: str | None = Field(None, max_length=1024)
    smb_host: str | None = Field(None, max_length=255)
    smb_share: str | None = Field(None, max_length=255)
    smb_username: str | None = Field(None, max_length=255)
    smb_password: str | None = Field(None, max_length=255)
    extensions: str | None = Field(None, max_length=255)
    recursive: bool | None = None
    schedule: str | None = Field(None, pattern="^(manual|hourly|daily|weekly)$")
    enabled: bool | None = None


def _validate(s: Source) -> None:
    if s.kind == "folder" and not s.path.startswith("/"):
        raise HTTPException(422, "Folder path must be an absolute path inside the container, e.g. /app/archive")
    if s.kind == "smb" and (not s.smb_host or not s.smb_share):
        raise HTTPException(422, "SMB host and share are required")


def source_out(s: Source) -> dict:
    return {"id": s.id, "project_id": s.project_id, "name": s.name, "kind": s.kind, "path": s.path,
            "smb_host": s.smb_host, "smb_share": s.smb_share, "smb_username": s.smb_username,
            "smb_password": mask(s.smb_password), "extensions": s.extensions, "recursive": s.recursive,
            "schedule": s.schedule, "enabled": s.enabled,
            "writable": s.kind == "folder" and folders.is_writable(s.path), "last_status": s.last_status,
            "last_sync_at": s.last_sync_at.isoformat() if s.last_sync_at else None,
            "created_at": s.created_at.isoformat()}


def source_or_404(db: Session, sid: int) -> Source:
    s = db.get(Source, sid)
    if s is None:
        raise HTTPException(404, "Source not found")
    return s


@router.get("/folders", summary="Folders mapped into the container",
            description="Volume mappings the container can see (DocRag's own data folder excluded), with whether "
                        "they are writable. Use a path as a folder archive; writable ones can also receive uploads.")
def list_folders():
    items = folders.mapped_folders()
    return {"items": items, "total": len(items)}


@router.get("/projects/{project_id}/sources", summary="List archive sources of a project")
def list_sources(project_id: int, db: Session = Depends(get_db)):
    project_or_404(db, project_id)
    rows = db.query(Source).filter(Source.project_id == project_id).order_by(Source.name).all()
    return {"items": [source_out(s) for s in rows], "total": len(rows)}


@router.post("/projects/{project_id}/sources", status_code=201, summary="Add a folder or SMB archive")
def create_source(project_id: int, body: SourceIn, db: Session = Depends(get_db)):
    project_or_404(db, project_id)
    s = Source(project_id=project_id, **body.model_dump())
    _validate(s)
    db.add(s)
    db.commit()
    return source_out(s)


@router.patch("/sources/{source_id}", summary="Update a source")
def update_source(source_id: int, body: SourcePatch, db: Session = Depends(get_db)):
    s = source_or_404(db, source_id)
    for k, v in body.model_dump(exclude_unset=True).items():
        if v is None or (k == "smb_password" and v.startswith("••••")):
            continue
        setattr(s, k, v.strip() if isinstance(v, str) and k != "smb_password" else v)
    _validate(s)
    db.commit()
    return source_out(s)


@router.delete("/sources/{source_id}", summary="Remove a source and the documents it added")
def delete_source(source_id: int, db: Session = Depends(get_db)):
    s = source_or_404(db, source_id)
    doc_ids = [d.id for d in db.query(Document).filter(Document.source_id == s.id).all()]
    if doc_ids:
        db.query(Chunk).filter(Chunk.document_id.in_(doc_ids)).delete()
    db.delete(s)
    db.commit()
    for did in doc_ids:
        try:
            Qdrant().delete_by("document_id", did)
        except VectorStoreError:
            break
    return {"deleted": True, "id": source_id, "documents_removed": len(doc_ids)}


@router.post("/sources/{source_id}/test", summary="Check that the archive is reachable and list a sample")
def test_source(source_id: int, db: Session = Depends(get_db)):
    s = source_or_404(db, source_id)
    try:
        return svc.test_source(s)
    except svc.SourceError as exc:
        return {"ok": False, "error": str(exc)}


@router.post("/sources/{source_id}/sync", status_code=202, summary="Sync the archive now (runs in background)")
def sync_source(source_id: int, db: Session = Depends(get_db)):
    source_or_404(db, source_id)

    def run():
        try:
            svc.sync_source(source_id)
        except svc.SourceError:
            pass

    threading.Thread(target=run, name=f"sync-{source_id}", daemon=True).start()
    return {"started": True, "id": source_id}

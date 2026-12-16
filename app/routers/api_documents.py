"""Documents: upload, web URLs, list, chunks, download, re-index, delete."""

from __future__ import annotations

import hashlib
import mimetypes
import uuid
from pathlib import Path

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, UploadFile
from fastapi.responses import FileResponse, Response
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.config import settings as env
from app.database import get_db
from app.deps import api_principal
from app.models import Chunk, Document, Source
from app.routers.api_projects import project_or_404
from app.services import folders, ingest
from app.services.extract import SUPPORTED_EXTENSIONS, ExtractError, kind_for
from app.services.sources import allowed_extensions
from app.services.vectorstore import Qdrant, VectorStoreError

router = APIRouter(prefix="/api/v1", tags=["Documents"], dependencies=[Depends(api_principal)])


def doc_out(d: Document) -> dict:
    return {
        "id": d.id, "project_id": d.project_id, "source_id": d.source_id, "filename": d.filename, "kind": d.kind,
        "size": d.size, "status": d.status, "embedded": d.embedded, "error": d.error, "chunk_count": d.chunk_count,
        "page_count": d.page_count, "url": d.source_ref if d.kind == "web" else None,
        "origin": "web" if d.kind == "web" else ("archive" if d.source_id else "upload"),
        "created_at": d.created_at.isoformat(), "indexed_at": d.indexed_at.isoformat() if d.indexed_at else None,
    }


def doc_or_404(db: Session, doc_id: int) -> Document:
    d = db.get(Document, doc_id)
    if d is None:
        raise HTTPException(404, "Document not found")
    return d


@router.get("/projects/{project_id}/documents", summary="List documents in a project")
def list_documents(project_id: int, status: str | None = Query(None, pattern="^(pending|processing|indexed|error)$"),
                   q: str | None = Query(None, max_length=200), limit: int = Query(200, ge=1, le=1000),
                   offset: int = Query(0, ge=0), db: Session = Depends(get_db)):
    project_or_404(db, project_id)
    query = db.query(Document).filter(Document.project_id == project_id)
    if status:
        query = query.filter(Document.status == status)
    if q:
        query = query.filter(Document.filename.ilike(f"%{q}%"))
    total = query.count()
    rows = query.order_by(Document.created_at.desc(), Document.id.desc()).offset(offset).limit(limit).all()
    return {"items": [doc_out(d) for d in rows], "total": total, "limit": limit, "offset": offset}


def folder_target(db: Session, project_id: int, source_id: int, subfolder: str = "") -> tuple[Source, Path]:
    """A folder archive of this project that files can be saved into, plus the (created) target folder."""
    src = db.get(Source, source_id)
    if src is None or src.project_id != project_id:
        raise HTTPException(404, "Archive not found in this project")
    if src.kind != "folder":
        raise HTTPException(422, "Files can only be saved into a mounted folder archive, not a direct SMB share")
    if subfolder.strip().strip("/") and not src.recursive:
        raise HTTPException(422, "This archive does not include sub-folders; leave the sub-folder empty")
    try:
        return src, folders.check_folder(src.path, subfolder)
    except folders.FolderError as exc:
        raise HTTPException(422, str(exc)) from None


def attach_to_folder(doc: Document, src: Source, folder: Path, stored: Path, name: str) -> None:
    """Move a stored file into a folder archive and turn the document into an archive document."""
    if not name.lower().endswith(allowed_extensions(src)):
        raise HTTPException(422, f"Archive '{src.name}' only indexes: {src.extensions}")
    try:
        target = folders.move_into(stored, folder, name)
    except folders.FolderError as exc:
        raise HTTPException(422, str(exc)) from None
    doc.source_id, doc.source_ref, doc.storage_path = src.id, str(target), ""
    doc.source_mtime = target.stat().st_mtime
    doc.filename = str(target.relative_to(Path(src.path)))[:512]


@router.post("/projects/{project_id}/documents", status_code=201, summary="Upload one or more files",
             description=f"Multipart field `files`. Supported: {', '.join(SUPPORTED_EXTENSIONS)}. "
                         "Optional `source_id` (a mounted folder archive of this project that is mapped read/write) "
                         "and `subfolder`: the files are saved in that folder instead of DocRag's data volume and "
                         "indexed from there.")
async def upload_documents(project_id: int, files: list[UploadFile] = File(...), source_id: int | None = Form(None),
                           subfolder: str = Form("", max_length=255), db: Session = Depends(get_db)):
    project_or_404(db, project_id)
    target = folder_target(db, project_id, source_id, subfolder) if source_id else None
    limit = env.max_upload_mb * 1024 * 1024
    created, skipped = [], []
    target_dir = env.uploads_dir / str(project_id)
    target_dir.mkdir(parents=True, exist_ok=True)
    for up in files:
        name = Path(up.filename or "upload").name[:255]
        kind = kind_for(name)
        if kind is None:
            skipped.append({"filename": name, "reason": "unsupported file type"})
            continue
        stored = target_dir / f"{uuid.uuid4().hex}{Path(name).suffix.lower()}"
        h, size = hashlib.sha256(), 0
        too_big = False
        with stored.open("wb") as fh:
            while block := await up.read(1 << 20):
                size += len(block)
                if size > limit:
                    too_big = True
                    break
                h.update(block)
                fh.write(block)
        if too_big or size == 0:
            stored.unlink(missing_ok=True)
            skipped.append({"filename": name, "reason": f"larger than {env.max_upload_mb} MB" if too_big else "empty"})
            continue
        digest = h.hexdigest()
        dup = db.query(Document).filter(Document.project_id == project_id, Document.sha256 == digest).first()
        if dup:
            stored.unlink(missing_ok=True)
            skipped.append({"filename": name, "reason": f"duplicate of '{dup.filename}'", "document_id": dup.id})
            continue
        doc = Document(project_id=project_id, filename=name, kind=kind, size=size, sha256=digest,
                       storage_path=str(stored.relative_to(env.uploads_dir)), status="pending")
        if target:
            try:
                attach_to_folder(doc, target[0], target[1], stored, name)
            except HTTPException as exc:
                stored.unlink(missing_ok=True)
                skipped.append({"filename": name, "reason": exc.detail})
                continue
        db.add(doc)
        db.commit()
        ingest.enqueue(doc.id, "full")
        created.append(doc_out(doc))
    return {"created": created, "skipped": skipped}


class UrlIn(BaseModel):
    url: str = Field(min_length=8, max_length=2048, pattern=r"^https?://\S+$")


@router.post("/projects/{project_id}/documents/url", status_code=201, summary="Add and index a web page")
def add_url(project_id: int, body: UrlIn, db: Session = Depends(get_db)):
    project_or_404(db, project_id)
    existing = db.query(Document).filter(Document.project_id == project_id, Document.kind == "web",
                                         Document.source_ref == body.url).first()
    if existing:
        raise HTTPException(409, "This URL is already in the project")
    doc = Document(project_id=project_id, filename=body.url[:500], kind="web", source_ref=body.url, status="pending")
    db.add(doc)
    db.commit()
    ingest.enqueue(doc.id, "full")
    return doc_out(doc)


@router.get("/documents/{doc_id}", summary="Get a document")
def get_document(doc_id: int, db: Session = Depends(get_db)):
    return doc_out(doc_or_404(db, doc_id))


@router.get("/documents/{doc_id}/chunks", summary="List the chunks of a document with their positions")
def get_chunks(doc_id: int, around: int | None = Query(None, description="Only this chunk id and its neighbours"),
               db: Session = Depends(get_db)):
    d = doc_or_404(db, doc_id)
    query = db.query(Chunk).filter(Chunk.document_id == d.id)
    if around is not None:
        c = db.get(Chunk, around)
        if c is None or c.document_id != d.id:
            raise HTTPException(404, "Chunk not found")
        query = query.filter(Chunk.idx.between(c.idx - 1, c.idx + 1))
    rows = query.order_by(Chunk.idx).limit(2000).all()
    return {"document": doc_out(d), "items": [
        {"id": c.id, "index": c.idx, "page": c.page, "location": c.location, "char_start": c.char_start,
         "char_end": c.char_end, "tokens": c.tokens, "text": c.text} for c in rows]}


@router.get("/documents/{doc_id}/download", summary="Download the original file")
def download(doc_id: int, db: Session = Depends(get_db)):
    d = doc_or_404(db, doc_id)
    if d.kind == "web":
        raise HTTPException(400, "Web pages have no stored file; open the URL instead")
    ctype = mimetypes.guess_type(d.filename)[0] or "application/octet-stream"
    fname = Path(d.filename).name
    if d.storage_path:
        path = env.uploads_dir / d.storage_path
        if not path.is_file():
            raise HTTPException(404, "Stored file is missing")
        return FileResponse(path, media_type=ctype, filename=fname)
    source = db.get(Source, d.source_id) if d.source_id else None
    try:
        data = ingest.read_document_bytes(d, source)
    except (OSError, ExtractError) as exc:
        raise HTTPException(502, f"Cannot read file from archive: {exc}") from None
    return Response(data, media_type=ctype, headers={"Content-Disposition": f'attachment; filename="{fname}"'})


class MoveIn(BaseModel):
    source_id: int
    subfolder: str = Field("", max_length=255)


@router.post("/documents/{doc_id}/move", summary="Move an uploaded file into a mounted folder archive",
             description="The file leaves DocRag's data volume and is stored in the folder archive (which must be "
                         "mapped read/write). The document keeps its index; from then on it follows the archive.")
def move_document(doc_id: int, body: MoveIn, db: Session = Depends(get_db)):
    d = doc_or_404(db, doc_id)
    if d.source_id or not d.storage_path:
        raise HTTPException(400, "Only uploaded files can be moved into a folder")
    src, folder = folder_target(db, d.project_id, body.source_id, body.subfolder)
    stored = env.uploads_dir / d.storage_path
    if not stored.is_file():
        raise HTTPException(404, "Stored file is missing")
    attach_to_folder(d, src, folder, stored, Path(d.filename).name)
    db.commit()
    return doc_out(d)


@router.post("/documents/{doc_id}/reindex", summary="Extract, chunk and embed this document again")
def reindex(doc_id: int, db: Session = Depends(get_db)):
    d = doc_or_404(db, doc_id)
    d.status, d.error = "pending", ""
    db.commit()
    ingest.enqueue(d.id, "full")
    return doc_out(d)


@router.delete("/documents/{doc_id}", summary="Delete a document and its vectors")
def delete_document(doc_id: int, db: Session = Depends(get_db)):
    d = doc_or_404(db, doc_id)
    if d.source_id:
        raise HTTPException(400, "Archive documents follow their source; remove the file or the source instead")
    path = env.uploads_dir / d.storage_path if d.storage_path else None
    db.query(Chunk).filter(Chunk.document_id == d.id).delete()
    db.delete(d)
    db.commit()
    if path:
        path.unlink(missing_ok=True)
    try:
        Qdrant().delete_by("document_id", doc_id)
    except VectorStoreError:
        pass
    return {"deleted": True, "id": doc_id}

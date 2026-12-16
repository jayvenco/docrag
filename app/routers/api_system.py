"""System: status, settings, index, backups, logs, API tokens, preferences."""

from __future__ import annotations

import tempfile
from pathlib import Path

from fastapi import APIRouter, Depends, File, HTTPException, Query, UploadFile
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field
from sqlalchemy import func
from sqlalchemy.orm import Session

from app import __version__
from app.config import FONTS, THEMES
from app.config import settings as env
from app.database import get_db
from app.deps import Principal, api_principal, require_session
from app.logging_setup import read_log
from app.models import ApiToken, Chunk, Document, Project, utcnow
from app.security import hash_token, new_api_token
from app.services import backup, ingest, settings_store, updates
from app.services.embeddings import EmbeddingError, ollama_status
from app.services.extract import ocr_available
from app.services.llm import PROVIDERS, test_provider
from app.services.vectorstore import Qdrant, VectorStoreError

router = APIRouter(prefix="/api/v1", dependencies=[Depends(api_principal)])


# Status ------------------------------------------------------------------------
@router.get("/status", tags=["System"], summary="Version, services and index status")
def status(db: Session = Depends(get_db), principal: Principal = Depends(api_principal)):
    return {
        "version": __version__,
        "auth": principal.label,
        "scope": principal.scope,
        "qdrant": Qdrant().status(),
        "ollama": ollama_status(),
        "index": ingest.index_state(),
        "queue": ingest.queue_status(),
        "llm_provider": settings_store.get("llm_provider"),
        "ocr_available": ocr_available(),
        "counts": {
            "projects": db.query(func.count(Project.id)).scalar(),
            "documents": db.query(func.count(Document.id)).scalar(),
            "chunks": db.query(func.count(Chunk.id)).scalar(),
            "unembedded": db.query(func.count(Document.id)).filter(Document.status == "indexed",
                                                                   Document.embedded.is_(False)).scalar(),
        },
        "update": updates.cached_info(),
    }


# Settings ----------------------------------------------------------------------
@router.get("/settings", tags=["Settings"], summary="Get settings (secrets masked)")
def get_settings():
    return settings_store.public_settings()


@router.patch("/settings", tags=["Settings"], summary="Update settings (send only changed keys)")
def patch_settings(body: dict):
    try:
        settings_store.set_many(body)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from None
    return {"settings": settings_store.public_settings(), "index": ingest.index_state()}


class TestIn(BaseModel):
    target: str = Field(pattern="^(qdrant|ollama|embedding|ollama_llm|openai|anthropic|rerank)$")
    model: str | None = None


@router.post("/settings/test", tags=["Settings"], summary="Test a connection (Qdrant, Ollama, LLM providers)")
def test_connection(body: TestIn):
    if body.target == "qdrant":
        return Qdrant().status()
    if body.target == "ollama":
        return ollama_status()
    if body.target == "embedding":
        from app.services.embeddings import probe_dimension

        try:
            return {"ok": True, "model": settings_store.get("embedding_model"), "vector_size": probe_dimension()}
        except EmbeddingError as exc:
            return {"ok": False, "error": str(exc)}
    if body.target == "rerank":
        return _test_rerank()
    provider = "ollama" if body.target == "ollama_llm" else body.target
    return test_provider(provider, body.model)


def _test_rerank() -> dict:
    from app.services import rerank

    mode = settings_store.get("rerank_mode")
    docs = ["Paris is the capital of France.", "Bananas are rich in potassium."]
    try:
        if mode == "llm":
            scores = rerank.llm_scores("What is the capital of France?", docs, None, None)
        else:
            scores = rerank.endpoint_scores("What is the capital of France?", docs, timeout=15)
    except rerank.RerankError as exc:
        return {"ok": False, "error": str(exc)}
    shown = [None if s == float("-inf") else s for s in scores]
    return {"ok": scores[0] > scores[1], "mode": mode, "scores": shown,
            **({} if scores[0] > scores[1] else {"error": "The reranker ranked the wrong passage first"})}


@router.get("/models", tags=["Settings"], summary="Available providers and local Ollama models")
def models():
    return {"providers": list(PROVIDERS), "ollama": ollama_status().get("models", []),
            "defaults": {p: settings_store.get(f"{p}_model") for p in PROVIDERS},
            "default_provider": settings_store.get("llm_provider")}


# Index -------------------------------------------------------------------------
@router.get("/index", tags=["Index"], summary="Embedding model / vector size of the index")
def index_info():
    return {**ingest.index_state(), "queue": ingest.queue_status(), "qdrant": Qdrant().status()}


@router.post("/index/reindex", tags=["Index"], summary="Rebuild the vector index for the current embedding model")
def reindex_all():
    try:
        n = ingest.rebuild_index()
    except (EmbeddingError, VectorStoreError) as exc:
        raise HTTPException(503, str(exc)) from None
    return {"queued": n, **ingest.index_state()}


@router.post("/index/retry", tags=["Index"], summary="Retry embedding documents that are not in the vector index")
def retry_embedding():
    return {"queued": ingest.retry_unembedded()}


# Backups -----------------------------------------------------------------------
@router.get("/backups", tags=["Backups"], summary="List backups")
def list_backups():
    return {"items": backup.list_backups(), "settings": {k: settings_store.get(k) for k in (
        "backup_enabled", "backup_interval_days", "backup_keep", "backup_include_uploads")},
        "last_auto": settings_store.get_state("backup.last_auto")}


@router.post("/backups", status_code=201, tags=["Backups"], summary="Create a backup now")
def create_backup():
    try:
        p = backup.create_backup("backup")
    except Exception as exc:
        raise HTTPException(500, f"Backup failed: {exc}") from None
    return {"name": p.name, "size": p.stat().st_size}


@router.get("/backups/{name}", tags=["Backups"], summary="Download a backup")
def download_backup(name: str):
    try:
        p = backup.safe_path(name)
    except backup.BackupError as exc:
        raise HTTPException(404, str(exc)) from None
    return FileResponse(p, media_type="application/zip", filename=p.name)


@router.delete("/backups/{name}", tags=["Backups"], summary="Delete a backup")
def delete_backup(name: str):
    try:
        backup.safe_path(name).unlink()
    except backup.BackupError as exc:
        raise HTTPException(404, str(exc)) from None
    return {"deleted": True, "name": name}


@router.post("/backups/import", status_code=201, tags=["Backups"], summary="Upload a backup zip (does not restore)")
async def import_backup(file: UploadFile = File(...)):
    with tempfile.NamedTemporaryFile(dir=env.backup_dir, suffix=".upload", delete=False) as tmp:
        while block := await file.read(1 << 20):
            tmp.write(block)
        tmp_path = Path(tmp.name)
    try:
        p = backup.import_backup(tmp_path)
    except backup.BackupError as exc:
        tmp_path.unlink(missing_ok=True)
        raise HTTPException(422, str(exc)) from None
    return {"name": p.name, "size": p.stat().st_size}


@router.post("/backups/{name}/restore", tags=["Backups"],
             summary="Restore a backup (a safety copy of the current state is made first)")
def restore_backup(name: str):
    try:
        return backup.restore_backup(backup.safe_path(name))
    except backup.BackupError as exc:
        raise HTTPException(422, str(exc)) from None


# Logs --------------------------------------------------------------------------
@router.get("/logs", tags=["System"], summary="Recent log entries (newest first)")
def logs(limit: int = Query(300, ge=1, le=2000), level: str = Query("", pattern="^(|DEBUG|INFO|WARNING|ERROR)$"),
         q: str = Query("", max_length=200)):
    return {"items": read_log(limit, level, q)}


# Preferences -------------------------------------------------------------------
class PrefsIn(BaseModel):
    theme: str | None = None
    font: str | None = None


@router.patch("/me/preferences", tags=["Account"], summary="Save theme and font (web session only)")
def save_prefs(body: PrefsIn, principal: Principal = Depends(require_session), db: Session = Depends(get_db)):
    user = db.merge(principal.user)
    if body.theme is not None:
        if body.theme not in THEMES:
            raise HTTPException(422, f"theme must be one of {', '.join(THEMES)}")
        user.theme = body.theme
    if body.font is not None:
        if body.font not in FONTS:
            raise HTTPException(422, f"font must be one of {', '.join(FONTS)}")
        user.font = body.font
    db.commit()
    return {"theme": user.theme, "font": user.font}


# API tokens (managed from the web UI only) -------------------------------------
class TokenIn(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    scope: str = Field("read", pattern="^(read|write)$")


def token_out(t: ApiToken) -> dict:
    return {"id": t.id, "name": t.name, "prefix": t.prefix, "scope": t.scope, "created_at": t.created_at.isoformat(),
            "last_used_at": t.last_used_at.isoformat() if t.last_used_at else None,
            "revoked_at": t.revoked_at.isoformat() if t.revoked_at else None}


@router.get("/tokens", tags=["Tokens"], summary="List API tokens (web session only)")
def list_tokens(_: Principal = Depends(require_session), db: Session = Depends(get_db)):
    return {"items": [token_out(t) for t in db.query(ApiToken).order_by(ApiToken.created_at.desc()).all()]}


@router.post("/tokens", status_code=201, tags=["Tokens"], summary="Create an API token (shown once)")
def create_token(body: TokenIn, _: Principal = Depends(require_session), db: Session = Depends(get_db)):
    raw = new_api_token()
    t = ApiToken(name=body.name.strip(), token_hash=hash_token(raw), prefix=raw[:10], scope=body.scope)
    db.add(t)
    db.commit()
    return {**token_out(t), "token": raw}


@router.post("/tokens/{token_id}/revoke", tags=["Tokens"], summary="Revoke an API token")
def revoke_token(token_id: int, _: Principal = Depends(require_session), db: Session = Depends(get_db)):
    t = db.get(ApiToken, token_id)
    if t is None:
        raise HTTPException(404, "Token not found")
    t.revoked_at = t.revoked_at or utcnow()
    db.commit()
    return token_out(t)


@router.delete("/tokens/{token_id}", tags=["Tokens"], summary="Delete a revoked API token")
def delete_token(token_id: int, _: Principal = Depends(require_session), db: Session = Depends(get_db)):
    t = db.get(ApiToken, token_id)
    if t is None:
        raise HTTPException(404, "Token not found")
    db.delete(t)
    db.commit()
    return {"deleted": True, "id": token_id}


@router.post("/updates/check", tags=["System"], summary="Check GitHub for a newer release")
def check_updates():
    return updates.check(force=True)

"""Knowledge graph API: status, build/clear, graph view data and entity details."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.orm import Session

from app.database import get_db
from app.deps import api_principal
from app.models import GraphChunkState
from app.routers.api_projects import project_or_404
from app.services import graph

router = APIRouter(prefix="/api/v1", tags=["Knowledge graph"], dependencies=[Depends(api_principal)])


@router.get("/projects/{project_id}/graph/status", summary="Knowledge graph progress and size")
def graph_status(project_id: int, db: Session = Depends(get_db)):
    project_or_404(db, project_id)
    return graph.status(project_id)


@router.post("/projects/{project_id}/graph/build",
             summary="Enable the knowledge graph and extract entities from all unprocessed chunks",
             description="Runs in the background, chunk by chunk. `retry_failed=true` also retries chunks whose "
                         "extraction failed before.")
def graph_build(project_id: int, retry_failed: bool = Query(False), db: Session = Depends(get_db)):
    p = project_or_404(db, project_id)
    p.graph_enabled = True
    if retry_failed:
        db.query(GraphChunkState).filter(GraphChunkState.project_id == project_id,
                                         GraphChunkState.ok.is_(False)).delete()
    db.commit()
    graph.enqueue(project_id)
    return graph.status(project_id)


@router.delete("/projects/{project_id}/graph", summary="Delete the knowledge graph (and turn it off)")
def graph_clear(project_id: int, db: Session = Depends(get_db)):
    p = project_or_404(db, project_id)
    p.graph_enabled = False
    db.commit()
    graph.clear(project_id)
    return graph.status(project_id)


@router.get("/projects/{project_id}/graph", summary="Entities and relationships for the graph view",
            description="Without `q` the best connected entities; with `q` the matching entities and neighbours.")
def graph_view(project_id: int, q: str = Query("", max_length=500), limit: int = Query(120, ge=10, le=400),
               db: Session = Depends(get_db)):
    project_or_404(db, project_id)
    return graph.overview(project_id, q, limit)


@router.get("/projects/{project_id}/graph/entities/{entity_id}",
            summary="One entity: merged description, relationships and the chunks that mention it")
def graph_entity(project_id: int, entity_id: int, db: Session = Depends(get_db)):
    project_or_404(db, project_id)
    detail = graph.entity_detail(project_id, entity_id)
    if detail is None:
        raise HTTPException(404, "Entity not found")
    return detail

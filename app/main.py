"""DocRag application entry point."""

from __future__ import annotations

import logging
import os
import time
from contextlib import asynccontextmanager
from urllib.parse import urlsplit

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.openapi.utils import get_openapi
from fastapi.responses import JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles

from app import __version__
from app.config import BASE_DIR, settings
from app.database import SessionLocal, init_db, ping
from app.deps import SAFE_METHODS, RedirectTo, base
from app.logging_setup import setup_logging
from app.models import User
from app.routers import api_documents, api_graph, api_projects, api_sources, api_system, pages
from app.security import hash_password

setup_logging()
log = logging.getLogger("docrag")

CSP = ("default-src 'self'; img-src 'self' data: blob:; style-src 'self' 'unsafe-inline'; script-src 'self'; "
       "font-src 'self'; connect-src 'self'; frame-ancestors 'none'; base-uri 'self'; form-action 'self'; "
       "object-src 'none'; manifest-src 'self'; worker-src 'self'")


def seed_admin() -> None:
    with SessionLocal() as db:
        if db.query(User).count() == 0:
            db.add(User(username="admin", password_hash=hash_password("admin"), must_change_password=True,
                        theme=settings.default_theme, font=settings.default_font))
            db.commit()
            log.info("created default account admin/admin (password change required at first login)")


def start_background() -> None:
    from app.services import graph, ingest, scheduler

    if os.environ.get("DOCRAG_DISABLE_WORKER") != "1":
        ingest.start_worker()
        graph.start_worker()
    if os.environ.get("DOCRAG_DISABLE_SCHEDULER") != "1":
        scheduler.start()


@asynccontextmanager
async def lifespan(_app: FastAPI):
    from app.services import graph, ingest, scheduler

    init_db()
    seed_admin()
    start_background()
    log.info("DocRag %s started (data: %s, base path: '%s')", __version__, settings.data_dir, settings.base_path)
    yield
    log.info("shutting down")
    scheduler.stop()
    ingest.stop_worker()
    graph.stop_worker()


app = FastAPI(title="DocRag API", version=__version__, lifespan=lifespan, docs_url=None, redoc_url=None,
              openapi_url=None)
app.mount("/static", StaticFiles(directory=str(BASE_DIR / "static")), name="static")
app.include_router(pages.router)
app.include_router(api_projects.router)
app.include_router(api_documents.router)
app.include_router(api_sources.router)
app.include_router(api_system.router)
app.include_router(api_graph.router)


@app.get("/health", include_in_schema=False)
def health():
    return {"status": "ok", "version": __version__}


@app.get("/ready", include_in_schema=False)
def ready():
    if ping():
        return {"status": "ready", "database": "ok"}
    return JSONResponse({"status": "not ready", "database": "unreachable"}, status_code=503)


@app.get("/api/openapi.json", include_in_schema=False)
def openapi_spec(request: Request):
    if not app.openapi_schema:
        schema = get_openapi(
            title="DocRag API", version=__version__, routes=app.routes,
            description="REST API for DocRag. Authenticate with `Authorization: Bearer <token>` "
                        "(create tokens under API tokens in the web UI). Read tokens may only use GET.",
        )
        schema.setdefault("components", {})["securitySchemes"] = {
            "bearerAuth": {"type": "http", "scheme": "bearer"}}
        schema["security"] = [{"bearerAuth": []}]
        app.openapi_schema = schema
    return {**app.openapi_schema, "servers": [{"url": base(request) or "/"}]}


@app.exception_handler(RedirectTo)
async def _redirect(request: Request, exc: RedirectTo):
    return RedirectResponse(base(request) + exc.path, status_code=303)


@app.exception_handler(RequestValidationError)
async def _validation(request: Request, exc: RequestValidationError):
    errors = []
    for e in exc.errors():
        loc = ".".join(str(x) for x in e.get("loc", []) if x not in ("body", "query", "path"))
        errors.append({"field": loc, "message": e.get("msg", "")})
    msg = "; ".join(f"{e['field']}: {e['message']}" if e["field"] else e["message"] for e in errors)
    return JSONResponse({"detail": msg or "Invalid input", "errors": errors}, status_code=422)


def _origin_ok(request: Request) -> bool:
    origin = request.headers.get("origin") or request.headers.get("referer")
    if not origin:
        return False
    host = request.headers.get("x-forwarded-host") or request.headers.get("host", "")
    return urlsplit(origin).netloc.lower() == host.split(",")[0].strip().lower()


@app.middleware("http")
async def security_and_logging(request: Request, call_next):
    start = time.perf_counter()
    path = request.url.path.removeprefix(base(request))
    if (request.method not in SAFE_METHODS and not request.headers.get("authorization")
            and not _origin_ok(request)):
        log.warning("blocked cross-origin %s %s", request.method, path)
        response = JSONResponse({"detail": "Cross-origin request blocked (CSRF protection)"}, status_code=403)
    else:
        response = await call_next(request)
    h = response.headers
    h.setdefault("Content-Security-Policy", CSP)
    h.setdefault("X-Content-Type-Options", "nosniff")
    h.setdefault("X-Frame-Options", "DENY")
    h.setdefault("Referrer-Policy", "same-origin")
    h.setdefault("Permissions-Policy", "camera=(), microphone=(), geolocation=()")
    h.setdefault("Cross-Origin-Opener-Policy", "same-origin")
    if request.url.scheme == "https":
        h.setdefault("Strict-Transport-Security", "max-age=31536000")
    if path.startswith("/api/") or path in ("/login", "/account/password"):
        h.setdefault("Cache-Control", "no-store")
    if not path.startswith(("/static", "/health", "/ready")):
        log.info("%s %s %s", request.method, path, response.status_code, extra={
            "method": request.method, "path": path, "status": response.status_code,
            "duration_ms": round((time.perf_counter() - start) * 1000, 1),
            "client": request.client.host if request.client else ""})
    return response


def create_root_app() -> FastAPI:
    """Serve the app under BASE_PATH when one is configured (e.g. /docrag behind a proxy)."""
    if not settings.base_path:
        return app
    root = FastAPI(docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)
    root.mount(settings.base_path, app)

    @root.get("/health", include_in_schema=False)
    def root_health():
        return {"status": "ok", "version": __version__}

    @root.get("/ready", include_in_schema=False)
    def root_ready():
        return ready()

    @root.get("/", include_in_schema=False)
    def root_index():
        return RedirectResponse(settings.base_path + "/", status_code=307)

    return root


root_app = create_root_app()

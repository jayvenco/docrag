"""HTML pages: login, password change and the app shell pages."""

from __future__ import annotations

import logging

from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import FileResponse, RedirectResponse, Response
from sqlalchemy.orm import Session

from app import __version__
from app.config import BASE_DIR
from app.config import settings as env
from app.database import get_db
from app.deps import base, client_ip, optional_user, require_page_user
from app.models import Project, User
from app.security import (
    SESSION_COOKIE,
    create_session,
    hash_password,
    login_limiter,
    password_problem,
    verify_password,
)
from app.templating import render

router = APIRouter(include_in_schema=False)
log = logging.getLogger("docrag.auth")


def _redirect(request: Request, path: str) -> RedirectResponse:
    return RedirectResponse(base(request) + path, status_code=303)


def _secure(request: Request) -> bool:
    if env.cookie_secure == "true":
        return True
    if env.cookie_secure == "false":
        return False
    return request.url.scheme == "https"


def _set_session(request: Request, resp: Response, user: User) -> None:
    resp.set_cookie(SESSION_COOKIE, create_session(user.id, user.password_hash),
                    max_age=env.session_max_age_days * 86400, httponly=True, samesite="lax",
                    secure=_secure(request), path=base(request) or "/")


# Auth --------------------------------------------------------------------------
@router.get("/login")
def login_page(request: Request, user: User | None = Depends(optional_user)):
    if user is not None:
        return _redirect(request, "/")
    return render(request, "login.html")


@router.post("/login")
def login(request: Request, username: str = Form("", max_length=64), password: str = Form("", max_length=256),
          db: Session = Depends(get_db)):
    ip = client_ip(request)
    wait = login_limiter.retry_after(ip)
    if wait:
        log.warning("login blocked for %s (rate limit)", ip)
        return render(request, "login.html", error=f"Too many failed attempts. Try again in {wait // 60 + 1} min.",
                      username=username, status_code=429)
    user = db.query(User).filter(User.username == username.strip()).first()
    if user is None or not verify_password(password, user.password_hash):
        login_limiter.fail(ip)
        log.warning("failed login for '%s' from %s", username[:64], ip)
        return render(request, "login.html", error="Invalid username or password.", username=username,
                      status_code=401)
    login_limiter.reset(ip)
    log.info("login '%s' from %s", user.username, ip)
    resp = _redirect(request, "/account/password" if user.must_change_password else "/")
    _set_session(request, resp, user)
    return resp


@router.post("/logout")
def logout(request: Request):
    resp = _redirect(request, "/login")
    resp.delete_cookie(SESSION_COOKIE, path=base(request) or "/")
    return resp


@router.get("/account/password")
def password_page(request: Request, user: User = Depends(require_page_user)):
    return render(request, "password.html", user=user, forced=user.must_change_password)


@router.post("/account/password")
def change_password(request: Request, current: str = Form(..., max_length=256), new: str = Form(..., max_length=256),
                    confirm: str = Form(..., max_length=256), username: str = Form("", max_length=64),
                    user: User = Depends(require_page_user), db: Session = Depends(get_db)):
    user = db.merge(user)
    error = None
    new_username = username.strip() or user.username
    if not verify_password(current, user.password_hash):
        error = "Current password is incorrect."
    elif new != confirm:
        error = "The new passwords do not match."
    elif verify_password(new, user.password_hash):
        error = "The new password must differ from the current one."
    elif not 3 <= len(new_username) <= 64:
        error = "Username must be 3-64 characters."
    else:
        error = password_problem(new, new_username)
    if error:
        return render(request, "password.html", user=user, forced=user.must_change_password, error=error,
                      status_code=400)
    user.username = new_username
    user.password_hash = hash_password(new)
    user.must_change_password = False
    db.commit()
    log.info("password changed for '%s'", user.username)
    resp = _redirect(request, "/?welcome=1")
    _set_session(request, resp, user)
    return resp


# App pages ---------------------------------------------------------------------
@router.get("/")
def dashboard(request: Request, user: User = Depends(require_page_user)):
    return render(request, "dashboard.html", user=user, page="dashboard", title="Dashboard")


@router.get("/projects/{project_id}")
def project_page(project_id: int, request: Request, user: User = Depends(require_page_user),
                 db: Session = Depends(get_db)):
    p = db.get(Project, project_id)
    if p is None:
        return render(request, "error.html", user=user, title="Not found", message="This project does not exist.",
                      status_code=404)
    return render(request, "project.html", user=user, page=f"project-{p.id}", title=p.name, project=p)


@router.get("/settings")
def settings_page(request: Request, user: User = Depends(require_page_user)):
    return render(request, "settings.html", user=user, page="settings", title="Settings")


@router.get("/backups")
def backups_page(request: Request, user: User = Depends(require_page_user)):
    return render(request, "backups.html", user=user, page="backups", title="Backups")


@router.get("/tokens")
def tokens_page(request: Request, user: User = Depends(require_page_user)):
    return render(request, "tokens.html", user=user, page="tokens", title="API tokens")


@router.get("/logs")
def logs_page(request: Request, user: User = Depends(require_page_user)):
    return render(request, "logs.html", user=user, page="logs", title="Logs")


@router.get("/about")
def about_page(request: Request, user: User = Depends(require_page_user)):
    candidates = [BASE_DIR / "CHANGELOG.md", BASE_DIR.parent / "CHANGELOG.md"]
    changelog = next((c for c in candidates if c.exists()), None)
    text = changelog.read_text(encoding="utf-8") if changelog else ""
    return render(request, "about.html", user=user, page="about", title="About", changelog=text)


@router.get("/api/docs")
def api_docs(request: Request, user: User | None = Depends(optional_user)):
    return render(request, "api_docs.html", user=user, page="apidocs", title="API docs")


# PWA ---------------------------------------------------------------------------
@router.get("/manifest.webmanifest")
def manifest(request: Request):
    b = base(request)
    return {
        "name": "DocRag", "short_name": "DocRag", "description": "Chat with your documents",
        "start_url": f"{b}/", "scope": f"{b}/", "display": "standalone",
        "background_color": "#0b1220", "theme_color": "#0f766e",
        "icons": [{"src": f"{b}/static/pwa/icon-192.png", "sizes": "192x192", "type": "image/png"},
                  {"src": f"{b}/static/pwa/icon-512.png", "sizes": "512x512", "type": "image/png"},
                  {"src": f"{b}/static/pwa/icon-512.png", "sizes": "512x512", "type": "image/png",
                   "purpose": "maskable"}],
    }


@router.get("/sw.js")
def service_worker():
    return FileResponse(BASE_DIR / "static" / "js" / "sw.js", media_type="application/javascript",
                        headers={"Service-Worker-Allowed": "/", "Cache-Control": "no-cache"})


@router.get("/favicon.ico")
def favicon():
    return FileResponse(BASE_DIR / "static" / "img" / "favicon.png", media_type="image/png")


@router.get("/version")
def version():
    return {"version": __version__}

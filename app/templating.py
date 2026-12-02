"""Jinja2 setup and the shared page context."""

from __future__ import annotations

from fastapi import Request
from fastapi.templating import Jinja2Templates

from app import __version__
from app.config import BASE_DIR, FONTS, THEMES
from app.database import SessionLocal
from app.deps import base
from app.models import Project, User
from app.services import updates

templates = Jinja2Templates(directory=str(BASE_DIR / "templates"))

THEME_LABELS = {"light": "Light", "dark": "Dark", "nord": "Nord", "sand": "Sand", "ocean": "Ocean"}
FONT_LABELS = {"inter": "Inter", "roboto": "Roboto", "open-sans": "Open Sans", "lato": "Lato", "system": "System UI"}


def render(request: Request, name: str, user: User | None = None, status_code: int = 200, **ctx):
    from app.config import settings as env

    projects = []
    if user is not None and not user.must_change_password:
        with SessionLocal() as db:
            projects = [{"id": p.id, "name": p.name, "color": p.color}
                        for p in db.query(Project).order_by(Project.name).all()]
    context = {
        "user": user,
        "base": base(request),
        "version": __version__,
        "theme": user.theme if user else env.default_theme,
        "font": user.font if user else env.default_font,
        "themes": [(t, THEME_LABELS[t]) for t in THEMES],
        "fonts": [(f, FONT_LABELS[f]) for f in FONTS],
        "nav_projects": projects,
        "update": updates.cached_info() if user else {},
        **ctx,
    }
    return templates.TemplateResponse(request, name, context, status_code=status_code)

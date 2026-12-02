"""FastAPI dependencies for authentication."""

from __future__ import annotations

from dataclasses import dataclass

from fastapi import Depends, HTTPException, Request
from sqlalchemy.orm import Session

from app.config import settings
from app.database import get_db
from app.models import ApiToken, User, utcnow
from app.security import SESSION_COOKIE, api_limiter, hash_token, read_session

SAFE_METHODS = {"GET", "HEAD", "OPTIONS"}


class RedirectTo(Exception):
    def __init__(self, path: str) -> None:
        self.path = path


def base(request: Request) -> str:
    return request.scope.get("root_path", "") or settings.base_path


def client_ip(request: Request) -> str:
    return request.client.host if request.client else "unknown"


def session_user(request: Request, db: Session) -> User | None:
    token = request.cookies.get(SESSION_COOKIE)
    if not token:
        return None
    data = read_session(token)
    if data is None:
        return None
    uid, fp = data
    user = db.get(User, uid)
    if user is None or user.password_hash[-12:] != fp:
        return None
    return user


def optional_user(request: Request, db: Session = Depends(get_db)) -> User | None:
    return session_user(request, db)


def require_page_user(request: Request, db: Session = Depends(get_db)) -> User:
    """For HTML pages: redirect to login, or to the forced password change."""
    user = session_user(request, db)
    if user is None:
        raise RedirectTo("/login")
    if user.must_change_password and request.url.path.removeprefix(base(request)) != "/account/password":
        raise RedirectTo("/account/password")
    return user


@dataclass
class Principal:
    user: User | None
    token: ApiToken | None
    scope: str  # read | write

    @property
    def label(self) -> str:
        return f"token:{self.token.name}" if self.token else "session"


def api_principal(request: Request, db: Session = Depends(get_db)) -> Principal:
    auth = request.headers.get("authorization", "")
    if auth.lower().startswith("bearer "):
        raw = auth[7:].strip()
        tok = db.query(ApiToken).filter(ApiToken.token_hash == hash_token(raw)).first() if raw else None
        if tok is None or tok.revoked_at is not None:
            raise HTTPException(401, "Invalid or revoked API token", headers={"WWW-Authenticate": "Bearer"})
        if not api_limiter.allow(f"tok:{tok.id}", settings.api_rate_limit_per_minute):
            raise HTTPException(429, "Rate limit exceeded", headers={"Retry-After": "60"})
        now = utcnow()
        if tok.last_used_at is None or (now - tok.last_used_at).total_seconds() > 60:
            tok.last_used_at = now
            db.commit()
        principal = Principal(user=None, token=tok, scope=tok.scope)
    else:
        user = session_user(request, db)
        if user is None:
            raise HTTPException(401, "Not authenticated", headers={"WWW-Authenticate": "Bearer"})
        if user.must_change_password:
            raise HTTPException(403, "Password change required")
        principal = Principal(user=user, token=None, scope="write")
    if request.method not in SAFE_METHODS and principal.scope != "write":
        raise HTTPException(403, "This token has read-only scope")
    return principal


def require_session(principal: Principal = Depends(api_principal)) -> Principal:
    """Endpoints that must not be reachable with API tokens (e.g. token management)."""
    if principal.token is not None:
        raise HTTPException(403, "Only available from the web interface")
    return principal

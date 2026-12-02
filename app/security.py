"""Passwords, sessions, API tokens and rate limiting."""

from __future__ import annotations

import hashlib
import secrets
import threading
import time
from collections import defaultdict, deque

import bcrypt
from itsdangerous import BadSignature, SignatureExpired, URLSafeTimedSerializer

from app.config import SECRET_KEY, settings

SESSION_COOKIE = "docrag_session"
_serializer = URLSafeTimedSerializer(SECRET_KEY, salt="docrag-session")


# Passwords -------------------------------------------------------------------
def hash_password(password: str) -> str:
    return bcrypt.hashpw(password.encode()[:72], bcrypt.gensalt(rounds=12)).decode()


def verify_password(password: str, password_hash: str) -> bool:
    try:
        return bcrypt.checkpw(password.encode()[:72], password_hash.encode())
    except ValueError:
        return False


def password_problem(password: str, username: str = "") -> str | None:
    if len(password) < 8:
        return "Password must be at least 8 characters."
    if len(password.encode()) > 72:
        return "Password must be at most 72 bytes."
    if password.lower() in {"admin", "password", "12345678", username.lower()}:
        return "Choose a less obvious password."
    return None


# Sessions --------------------------------------------------------------------
def create_session(user_id: int, password_hash: str) -> str:
    # The hash fingerprint invalidates old sessions after a password change.
    return _serializer.dumps({"uid": user_id, "pw": password_hash[-12:]})


def read_session(token: str) -> tuple[int, str] | None:
    try:
        data = _serializer.loads(token, max_age=settings.session_max_age_days * 86400)
    except (BadSignature, SignatureExpired):
        return None
    if not isinstance(data, dict) or "uid" not in data:
        return None
    return int(data["uid"]), str(data.get("pw", ""))


# API tokens ------------------------------------------------------------------
def new_api_token() -> str:
    return "drg_" + secrets.token_urlsafe(32)


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


# Rate limiting ---------------------------------------------------------------
class LoginLimiter:
    """Counts failed logins per client; blocks after N failures inside the window."""

    def __init__(self) -> None:
        self._fails: dict[str, deque[float]] = defaultdict(deque)
        self._lock = threading.Lock()

    def _prune(self, key: str, now: float) -> deque[float]:
        q = self._fails[key]
        window = settings.login_window_minutes * 60
        while q and now - q[0] > window:
            q.popleft()
        return q

    def retry_after(self, key: str) -> int:
        with self._lock:
            now = time.monotonic()
            q = self._prune(key, now)
            if len(q) >= settings.login_max_attempts:
                return max(1, int(settings.login_window_minutes * 60 - (now - q[0])))
            return 0

    def fail(self, key: str) -> None:
        with self._lock:
            self._prune(key, time.monotonic()).append(time.monotonic())

    def reset(self, key: str) -> None:
        with self._lock:
            self._fails.pop(key, None)


class RequestLimiter:
    """Simple sliding-window limiter (requests per minute per key)."""

    def __init__(self) -> None:
        self._hits: dict[str, deque[float]] = defaultdict(deque)
        self._lock = threading.Lock()

    def allow(self, key: str, per_minute: int) -> bool:
        with self._lock:
            now = time.monotonic()
            q = self._hits[key]
            while q and now - q[0] > 60:
                q.popleft()
            if len(q) >= per_minute:
                return False
            q.append(now)
            return True


login_limiter = LoginLimiter()
api_limiter = RequestLimiter()

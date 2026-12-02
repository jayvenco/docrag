"""Environment configuration, validated at startup.

Everything has a sensible default so the container runs without any variables.
Values that can also be edited in the UI (model URLs, keys, backup policy) are only
*defaults* here: once saved in Settings, the database value wins.
"""

from __future__ import annotations

import os
import secrets
import sys
from pathlib import Path

from pydantic import ValidationError, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

BASE_DIR = Path(__file__).resolve().parent

THEMES = ("light", "dark", "nord", "sand", "ocean")
FONTS = ("inter", "roboto", "open-sans", "lato", "system")


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_ignore_empty=True, extra="ignore")

    data_dir: Path = Path("/app/data")
    base_path: str = ""
    log_level: str = "INFO"
    cookie_secure: str = "auto"  # auto | true | false
    session_max_age_days: int = 30
    max_upload_mb: int = 100
    default_theme: str = "light"
    default_font: str = "inter"

    qdrant_url: str = "http://qdrant:6333"
    qdrant_api_key: str = ""
    qdrant_collection: str = "docrag_chunks"
    ollama_url: str = "http://host.docker.internal:11434"
    embedding_model: str = "nomic-embed-text"

    llm_provider: str = "ollama"
    ollama_model: str = "llama3.2"
    openai_api_key: str = ""
    openai_model: str = "gpt-5-mini"
    openai_base_url: str = "https://api.openai.com/v1"
    anthropic_api_key: str = ""
    anthropic_model: str = "claude-sonnet-5-5"

    backup_enabled: bool = True
    backup_interval_days: int = 7
    backup_keep: int = 2

    update_check: bool = True
    login_max_attempts: int = 5
    login_window_minutes: int = 15
    api_rate_limit_per_minute: int = 240

    @field_validator("base_path")
    @classmethod
    def _base_path(cls, v: str) -> str:
        v = v.strip()
        if not v or v == "/":
            return ""
        if not v.startswith("/"):
            v = "/" + v
        return v.rstrip("/")

    @field_validator("log_level")
    @classmethod
    def _log_level(cls, v: str) -> str:
        v = v.upper()
        if v not in {"DEBUG", "INFO", "WARNING", "ERROR"}:
            raise ValueError("must be one of DEBUG, INFO, WARNING, ERROR")
        return v

    @field_validator("cookie_secure")
    @classmethod
    def _cookie_secure(cls, v: str) -> str:
        v = v.lower()
        if v not in {"auto", "true", "false"}:
            raise ValueError("must be auto, true or false")
        return v

    @field_validator("llm_provider")
    @classmethod
    def _provider(cls, v: str) -> str:
        v = v.lower()
        if v not in {"ollama", "openai", "anthropic"}:
            raise ValueError("must be ollama, openai or anthropic")
        return v

    @field_validator("qdrant_url", "ollama_url", "openai_base_url")
    @classmethod
    def _url(cls, v: str) -> str:
        v = v.strip().rstrip("/")
        if not (v.startswith("http://") or v.startswith("https://")):
            raise ValueError("must start with http:// or https://")
        return v

    @field_validator("default_theme")
    @classmethod
    def _theme(cls, v: str) -> str:
        if v not in THEMES:
            raise ValueError(f"must be one of {', '.join(THEMES)}")
        return v

    @field_validator("default_font")
    @classmethod
    def _font(cls, v: str) -> str:
        if v not in FONTS:
            raise ValueError(f"must be one of {', '.join(FONTS)}")
        return v

    @field_validator("session_max_age_days", "max_upload_mb", "backup_interval_days", "login_max_attempts",
                     "login_window_minutes", "api_rate_limit_per_minute")
    @classmethod
    def _positive(cls, v: int) -> int:
        if v < 1:
            raise ValueError("must be at least 1")
        return v

    @field_validator("backup_keep")
    @classmethod
    def _keep(cls, v: int) -> int:
        if v < 1 or v > 100:
            raise ValueError("must be between 1 and 100")
        return v

    # Derived paths -------------------------------------------------------
    @property
    def db_path(self) -> Path:
        return self.data_dir / "docrag.db"

    @property
    def uploads_dir(self) -> Path:
        return self.data_dir / "uploads"

    @property
    def backup_dir(self) -> Path:
        return self.data_dir / "backup"

    @property
    def logs_dir(self) -> Path:
        return self.data_dir / "logs"


def _load_settings() -> Settings:
    try:
        s = Settings()
    except ValidationError as exc:
        lines = ["", "DocRag: invalid configuration — fix these environment variables and restart:"]
        for err in exc.errors():
            name = str(err["loc"][0]).upper() if err["loc"] else "?"
            lines.append(f"  - {name}: {err['msg']}")
        print("\n".join(lines) + "\n", file=sys.stderr)
        raise SystemExit(2) from None
    try:
        for d in (s.data_dir, s.uploads_dir, s.backup_dir, s.logs_dir):
            d.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        print(f"\nDocRag: cannot create data folders under {s.data_dir}: {exc}\n"
              "Check that the volume is mounted and writable (PUID/PGID).\n", file=sys.stderr)
        raise SystemExit(2) from None
    return s


settings = _load_settings()


def _secret_key() -> str:
    """Session signing key, generated once and kept in the data volume."""
    env = os.environ.get("SECRET_KEY", "").strip()
    if env:
        return env
    path = settings.data_dir / ".secret_key"
    if path.exists():
        return path.read_text().strip()
    key = secrets.token_hex(32)
    path.write_text(key)
    try:
        path.chmod(0o600)
    except OSError:
        pass
    return key


SECRET_KEY = _secret_key()

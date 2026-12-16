"""Runtime settings stored in SQLite, with environment defaults.

A key that has never been saved falls back to the environment/default value from
``app.config``. Secrets are never returned in full by ``public_settings``.
"""

from __future__ import annotations

import json
from typing import Any

from app.config import settings as env
from app.database import SessionLocal
from app.models import Setting

# key -> (type, default factory, secret)
SCHEMA: dict[str, tuple[type, Any, bool]] = {
    "qdrant_url": (str, lambda: env.qdrant_url, False),
    "qdrant_api_key": (str, lambda: env.qdrant_api_key, True),
    "ollama_url": (str, lambda: env.ollama_url, False),
    "embedding_model": (str, lambda: env.embedding_model, False),
    "llm_provider": (str, lambda: env.llm_provider, False),
    "ollama_model": (str, lambda: env.ollama_model, False),
    "openai_api_key": (str, lambda: env.openai_api_key, True),
    "openai_model": (str, lambda: env.openai_model, False),
    "openai_base_url": (str, lambda: env.openai_base_url, False),
    "anthropic_api_key": (str, lambda: env.anthropic_api_key, True),
    "anthropic_model": (str, lambda: env.anthropic_model, False),
    "image_mode": (str, lambda: "auto", False),
    "vision_provider": (str, lambda: "", False),
    "vision_model": (str, lambda: "", False),
    "chunk_size": (int, lambda: 600, False),
    "chunk_overlap": (int, lambda: 80, False),
    "top_k": (int, lambda: 6, False),
    "max_context_tokens": (int, lambda: 6000, False),
    "query_rewrite": (bool, lambda: True, False),
    "rerank_mode": (str, lambda: "off", False),
    "graph_provider": (str, lambda: "", False),
    "graph_model": (str, lambda: "", False),
    "rerank_url": (str, lambda: "", False),
    "rerank_model": (str, lambda: "", False),
    "rerank_api_key": (str, lambda: "", True),
    "temperature": (float, lambda: 0.2, False),
    "max_answer_tokens": (int, lambda: 1500, False),
    "backup_enabled": (bool, lambda: env.backup_enabled, False),
    "backup_interval_days": (int, lambda: env.backup_interval_days, False),
    "backup_keep": (int, lambda: env.backup_keep, False),
    "backup_include_uploads": (bool, lambda: True, False),
    "update_check": (bool, lambda: env.update_check, False),
}

LIMITS = {
    "chunk_size": (200, 2000),
    "chunk_overlap": (0, 400),
    "top_k": (1, 30),
    "max_context_tokens": (500, 100000),
    "temperature": (0.0, 2.0),
    "max_answer_tokens": (100, 16000),
    "backup_interval_days": (1, 365),
    "backup_keep": (1, 100),
}
CHOICES = {"llm_provider": ("ollama", "openai", "anthropic"), "vision_provider": ("", "ollama", "openai", "anthropic"),
           "image_mode": ("auto", "vision", "ocr"), "rerank_mode": ("off", "endpoint", "llm"),
           "graph_provider": ("", "ollama", "openai", "anthropic")}
URL_KEYS = ("qdrant_url", "ollama_url", "openai_base_url", "rerank_url")
OPTIONAL_URL_KEYS = ("rerank_url",)


def _coerce(key: str, value: Any) -> Any:
    typ = SCHEMA[key][0]
    if typ is bool:
        if isinstance(value, str):
            return value.strip().lower() in {"1", "true", "yes", "on"}
        return bool(value)
    if typ is int:
        return int(value)
    if typ is float:
        return float(value)
    return str(value).strip()


def validate(key: str, value: Any) -> Any:
    if key not in SCHEMA:
        raise ValueError(f"Unknown setting: {key}")
    try:
        v = _coerce(key, value)
    except (TypeError, ValueError):
        raise ValueError(f"{key}: invalid value") from None
    if key in LIMITS:
        lo, hi = LIMITS[key]
        if not lo <= v <= hi:
            raise ValueError(f"{key}: must be between {lo} and {hi}")
    if key in CHOICES and v not in CHOICES[key]:
        raise ValueError(f"{key}: must be one of {', '.join(CHOICES[key])}")
    if key in URL_KEYS:
        v = v.rstrip("/")
        if not v and key in OPTIONAL_URL_KEYS:
            return v
        if not (v.startswith("http://") or v.startswith("https://")):
            raise ValueError(f"{key}: must start with http:// or https://")
    if key == "embedding_model" and not v:
        raise ValueError("embedding_model: required")
    return v


def get(key: str) -> Any:
    with SessionLocal() as db:
        row = db.get(Setting, key)
        if row is not None:
            try:
                return _coerce(key, json.loads(row.value)) if key in SCHEMA else json.loads(row.value)
            except (ValueError, TypeError):
                pass
    if key in SCHEMA:
        return SCHEMA[key][1]()
    return None


def get_all() -> dict[str, Any]:
    with SessionLocal() as db:
        rows = {r.key: r.value for r in db.query(Setting).all()}
    out = {}
    for key, (_t, default, _s) in SCHEMA.items():
        if key in rows:
            try:
                out[key] = _coerce(key, json.loads(rows[key]))
                continue
            except (ValueError, TypeError):
                pass
        out[key] = default()
    return out


def set_many(values: dict[str, Any]) -> dict[str, Any]:
    clean = {}
    for k, v in values.items():
        if SCHEMA.get(k, (None, None, False))[2] and isinstance(v, str) and v.startswith("••••"):
            continue  # masked secret sent back unchanged
        clean[k] = validate(k, v)
    with SessionLocal() as db:
        for k, v in clean.items():
            row = db.get(Setting, k)
            if row is None:
                db.add(Setting(key=k, value=json.dumps(v)))
            else:
                row.value = json.dumps(v)
        db.commit()
    return clean


def mask(value: str) -> str:
    if not value:
        return ""
    return "••••" + value[-4:] if len(value) > 8 else "••••"


def public_settings() -> dict[str, Any]:
    data = get_all()
    for key, (_t, _d, secret) in SCHEMA.items():
        if secret:
            data[key] = mask(data[key])
    return data


# Internal state (not user settings) ----------------------------------------
def get_state(key: str, default: Any = None) -> Any:
    with SessionLocal() as db:
        row = db.get(Setting, f"_state.{key}")
        if row is None:
            return default
        try:
            return json.loads(row.value)
        except ValueError:
            return default


def set_state(key: str, value: Any) -> None:
    with SessionLocal() as db:
        k = f"_state.{key}"
        row = db.get(Setting, k)
        if row is None:
            db.add(Setting(key=k, value=json.dumps(value)))
        else:
            row.value = json.dumps(value)
        db.commit()

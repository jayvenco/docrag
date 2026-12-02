"""Non-intrusive 'update available' check against GitHub releases (can be disabled)."""

from __future__ import annotations

import logging
import re
import time

import httpx

from app import __version__
from app.services import settings_store

log = logging.getLogger("docrag.updates")
REPO = "jayvenco/docrag"


def _parse(v: str) -> tuple[int, ...]:
    return tuple(int(x) for x in re.findall(r"\d+", v)[:3]) or (0,)


def check(force: bool = False) -> dict:
    if not settings_store.get("update_check"):
        return {"enabled": False, "current": __version__}
    cached = settings_store.get_state("update.info") or {}
    if not force and cached and time.time() - cached.get("checked", 0) < 6 * 3600:
        return cached
    info = {"enabled": True, "current": __version__, "checked": time.time(), "latest": None, "available": False}
    try:
        r = httpx.get(f"https://api.github.com/repos/{REPO}/releases/latest", timeout=6,
                      headers={"Accept": "application/vnd.github+json", "User-Agent": "DocRag"})
        if r.status_code == 200:
            data = r.json()
            latest = data.get("tag_name", "").lstrip("v")
            info.update(latest=latest, url=data.get("html_url"),
                        available=bool(latest) and _parse(latest) > _parse(__version__))
    except httpx.HTTPError as exc:
        log.info("update check failed: %s", exc.__class__.__name__)
        info["error"] = "offline"
    settings_store.set_state("update.info", info)
    return info


def cached_info() -> dict:
    info = settings_store.get_state("update.info") or {}
    if not settings_store.get("update_check"):
        return {"enabled": False, "current": __version__}
    info["current"] = __version__
    if info.get("latest"):
        info["available"] = _parse(info["latest"]) > _parse(__version__)
    return info

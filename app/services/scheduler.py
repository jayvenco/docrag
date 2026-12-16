"""One lightweight background thread: backups, archive syncs, embedding retries, update check."""

from __future__ import annotations

import logging
import threading
import time

from app.services import backup, graph, ingest, sources, updates

log = logging.getLogger("docrag.scheduler")
TICK_SECONDS = 60
_stop = threading.Event()
_thread: threading.Thread | None = None


def _tick(n: int) -> None:
    if backup.backup_due():
        try:
            backup.run_scheduled_backup()
        except Exception:
            log.exception("scheduled backup failed")
    for sid in sources.due_sources():
        try:
            sources.sync_source(sid)
        except Exception as exc:
            log.warning("scheduled sync of source %s failed: %s", sid, exc)
    if n % 10 == 0:  # every ~10 minutes
        try:
            ingest.retry_unembedded()
        except Exception:
            log.exception("embedding retry failed")
        try:
            graph.resume_all()
        except Exception:
            log.exception("graph resume failed")
    if n % 360 == 0:  # every ~6 hours
        updates.check(force=False)


def _run() -> None:
    n = 0
    _stop.wait(15)  # let the app finish starting
    while not _stop.is_set():
        started = time.monotonic()
        try:
            _tick(n)
        except Exception:
            log.exception("scheduler tick failed")
        n += 1
        _stop.wait(max(1, TICK_SECONDS - (time.monotonic() - started)))


def start() -> None:
    global _thread
    if _thread and _thread.is_alive():
        return
    _stop.clear()
    _thread = threading.Thread(target=_run, name="scheduler", daemon=True)
    _thread.start()


def stop(timeout: float = 5) -> None:
    _stop.set()
    if _thread:
        _thread.join(timeout)

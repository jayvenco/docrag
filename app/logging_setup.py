"""Structured JSON logging to stdout and a rotating file in /app/data/logs."""

from __future__ import annotations

import json
import logging
import logging.handlers
from datetime import datetime

from app.config import settings

LOG_FILE = settings.logs_dir / "docrag.log"


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        data = {
            "ts": datetime.fromtimestamp(record.created).astimezone().isoformat(timespec="seconds"),
            "level": record.levelname,
            "logger": record.name,
            "msg": record.getMessage(),
        }
        for key in ("method", "path", "status", "duration_ms", "client"):
            if hasattr(record, key):
                data[key] = getattr(record, key)
        if record.exc_info:
            data["exc"] = self.formatException(record.exc_info)
        return json.dumps(data, ensure_ascii=False)


def setup_logging() -> None:
    root = logging.getLogger()
    if getattr(root, "_docrag_configured", False):
        return
    root.setLevel(settings.log_level)
    fmt = JsonFormatter()
    stream = logging.StreamHandler()
    stream.setFormatter(fmt)
    handlers: list[logging.Handler] = [stream]
    try:
        fileh = logging.handlers.RotatingFileHandler(LOG_FILE, maxBytes=2_000_000, backupCount=3, encoding="utf-8")
        fileh.setFormatter(fmt)
        handlers.append(fileh)
    except OSError:
        pass
    root.handlers = handlers
    for name in ("uvicorn", "uvicorn.error"):
        lg = logging.getLogger(name)
        lg.handlers = []
        lg.propagate = True
    logging.getLogger("uvicorn.access").disabled = True  # replaced by our request log
    for noisy in ("httpx", "httpcore", "smbprotocol", "spnego", "pypdf"):
        logging.getLogger(noisy).setLevel(logging.WARNING)
    root._docrag_configured = True  # type: ignore[attr-defined]


def read_log(limit: int = 500, level: str = "", query: str = "") -> list[dict]:
    """Return the newest log entries (newest first)."""
    order = {"DEBUG": 10, "INFO": 20, "WARNING": 30, "ERROR": 40, "CRITICAL": 50}
    min_level = order.get(level.upper(), 0)
    files = [LOG_FILE] + [LOG_FILE.with_name(f"{LOG_FILE.name}.{i}") for i in (1, 2, 3)]
    out: list[dict] = []
    q = query.lower()
    for path in files:
        if not path.exists():
            continue
        try:
            lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            continue
        for line in reversed(lines):
            try:
                entry = json.loads(line)
            except ValueError:
                entry = {"ts": "", "level": "INFO", "logger": "", "msg": line}
            if order.get(entry.get("level", "INFO"), 20) < min_level:
                continue
            if q and q not in line.lower():
                continue
            out.append(entry)
            if len(out) >= limit:
                return out
    return out

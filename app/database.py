"""SQLite engine (WAL mode) and session helpers."""

from __future__ import annotations

from collections.abc import Generator

from sqlalchemy import create_engine, event, text
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from app.config import settings

engine = create_engine(
    f"sqlite:///{settings.db_path}",
    connect_args={"check_same_thread": False, "timeout": 30},
    pool_pre_ping=True,
)


@event.listens_for(engine, "connect")
def _sqlite_pragmas(dbapi_connection, _record) -> None:
    cur = dbapi_connection.cursor()
    cur.execute("PRAGMA journal_mode=WAL")
    cur.execute("PRAGMA synchronous=NORMAL")
    cur.execute("PRAGMA foreign_keys=ON")
    cur.execute("PRAGMA busy_timeout=30000")
    cur.close()


SessionLocal = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)


class Base(DeclarativeBase):
    pass


def get_db() -> Generator[Session, None, None]:
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


FTS_SQL = [
    """CREATE VIRTUAL TABLE IF NOT EXISTS chunks_fts USING fts5(
        text, content='chunks', content_rowid='id', tokenize='unicode61 remove_diacritics 2')""",
    """CREATE TRIGGER IF NOT EXISTS chunks_ai AFTER INSERT ON chunks BEGIN
        INSERT INTO chunks_fts(rowid, text) VALUES (new.id, new.text); END""",
    """CREATE TRIGGER IF NOT EXISTS chunks_ad AFTER DELETE ON chunks BEGIN
        INSERT INTO chunks_fts(chunks_fts, rowid, text) VALUES ('delete', old.id, old.text); END""",
    """CREATE TRIGGER IF NOT EXISTS chunks_au AFTER UPDATE ON chunks BEGIN
        INSERT INTO chunks_fts(chunks_fts, rowid, text) VALUES ('delete', old.id, old.text);
        INSERT INTO chunks_fts(rowid, text) VALUES (new.id, new.text); END""",
    # entity names, for matching question terms to graph nodes
    """CREATE VIRTUAL TABLE IF NOT EXISTS graph_entities_fts USING fts5(
        name, content='graph_entities', content_rowid='id', tokenize='unicode61 remove_diacritics 2')""",
    """CREATE TRIGGER IF NOT EXISTS graph_entities_ai AFTER INSERT ON graph_entities BEGIN
        INSERT INTO graph_entities_fts(rowid, name) VALUES (new.id, new.name); END""",
    """CREATE TRIGGER IF NOT EXISTS graph_entities_ad AFTER DELETE ON graph_entities BEGIN
        INSERT INTO graph_entities_fts(graph_entities_fts, rowid, name) VALUES ('delete', old.id, old.name); END""",
    """CREATE TRIGGER IF NOT EXISTS graph_entities_au AFTER UPDATE ON graph_entities BEGIN
        INSERT INTO graph_entities_fts(graph_entities_fts, rowid, name) VALUES ('delete', old.id, old.name);
        INSERT INTO graph_entities_fts(rowid, name) VALUES (new.id, new.name); END""",
    # relationship keywords and descriptions, for "global" (theme-level) questions
    """CREATE VIRTUAL TABLE IF NOT EXISTS graph_rel_fts USING fts5(
        keywords, description, content='graph_relation_mentions', content_rowid='id',
        tokenize='unicode61 remove_diacritics 2')""",
    """CREATE TRIGGER IF NOT EXISTS graph_rel_ai AFTER INSERT ON graph_relation_mentions BEGIN
        INSERT INTO graph_rel_fts(rowid, keywords, description) VALUES (new.id, new.keywords, new.description); END""",
    """CREATE TRIGGER IF NOT EXISTS graph_rel_ad AFTER DELETE ON graph_relation_mentions BEGIN
        INSERT INTO graph_rel_fts(graph_rel_fts, rowid, keywords, description)
        VALUES ('delete', old.id, old.keywords, old.description); END""",
]


# Columns added after 1.0.0: (table, column, DDL). create_all() only creates missing tables.
ADDED_COLUMNS = [
    ("projects", "graph_enabled", "BOOLEAN NOT NULL DEFAULT 0"),
    ("projects", "query_mode", "VARCHAR(16) NOT NULL DEFAULT ''"),
]


def init_db() -> None:
    from app import models  # noqa: F401  (register tables)

    Base.metadata.create_all(bind=engine)
    with engine.begin() as conn:
        for table, column, ddl in ADDED_COLUMNS:
            have = {r[1] for r in conn.execute(text(f"PRAGMA table_info({table})"))}
            if column not in have:
                conn.execute(text(f"ALTER TABLE {table} ADD COLUMN {column} {ddl}"))
        for stmt in FTS_SQL:
            conn.execute(text(stmt))


def ping() -> bool:
    try:
        with engine.connect() as conn:
            conn.execute(text("SELECT 1"))
        return True
    except Exception:
        return False

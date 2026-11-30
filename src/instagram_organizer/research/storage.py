"""SQLite research state and transactional stage boundaries."""

import json
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from tempfile import NamedTemporaryFile

SCHEMA = """
CREATE TABLE IF NOT EXISTS state (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS posts (
    post_id TEXT PRIMARY KEY,
    post_url TEXT NOT NULL UNIQUE,
    record TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS scores (
    post_id TEXT PRIMARY KEY REFERENCES posts(post_id),
    record TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS analyses (
    cache_key TEXT PRIMARY KEY, result TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS analysis_links (
    post_id TEXT PRIMARY KEY REFERENCES posts(post_id),
    cache_key TEXT NOT NULL REFERENCES analyses(cache_key),
    model TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS ai_attempts (
    id INTEGER PRIMARY KEY,
    cache_key TEXT NOT NULL,
    reserved_micro_usd INTEGER NOT NULL,
    claimed_at INTEGER NOT NULL,
    status TEXT NOT NULL
);
"""


def encode(value: object) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, allow_nan=False)


@contextmanager
def database(root: Path, *, readonly: bool = False) -> Iterator[sqlite3.Connection]:
    path = root.resolve() / "intelligence.sqlite3"
    if readonly:
        connection = sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True)
    else:
        root.mkdir(parents=True, exist_ok=True)
        connection = sqlite3.connect(path)
    try:
        connection.execute("PRAGMA foreign_keys = ON")
        if not readonly:
            connection.execute("PRAGMA journal_mode = WAL")
            connection.executescript(SCHEMA)
        yield connection
    finally:
        connection.close()


@contextmanager
def transaction(db: sqlite3.Connection, *, write: bool = False) -> Iterator[None]:
    db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
    with db:
        yield


def get_state(db: sqlite3.Connection, key: str) -> str | None:
    row = db.execute("SELECT value FROM state WHERE key = ?", (key,)).fetchone()
    return row[0] if row else None


def set_state(db: sqlite3.Connection, key: str, value: str) -> None:
    db.execute("INSERT OR REPLACE INTO state VALUES (?, ?)", (key, value))


def records(db: sqlite3.Connection, table: str) -> list[dict]:
    query = {
        "posts": "SELECT record FROM posts ORDER BY post_id",
        "scores": "SELECT record FROM scores ORDER BY post_id",
    }[table]
    return [json.loads(row[0]) for row in db.execute(query)]


def atomic_bytes(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=path.parent, delete=False) as temporary:
        temp_path = Path(temporary.name)
        try:
            temporary.write(data)
            temporary.close()
            temp_path.replace(path)
        finally:
            temp_path.unlink(missing_ok=True)

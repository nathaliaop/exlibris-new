from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any

import pytest

KOREADER_SCHEMA_20240905 = """
CREATE TABLE IF NOT EXISTS vocabulary (
    word          TEXT NOT NULL UNIQUE,
    title_id      INTEGER,
    create_time   INTEGER NOT NULL,
    review_time   INTEGER,
    due_time      INTEGER NOT NULL,
    review_count  INTEGER NOT NULL DEFAULT 0,
    prev_context  TEXT,
    next_context  TEXT,
    streak_count  INTEGER NOT NULL DEFAULT 0,
    highlight     TEXT,
    PRIMARY KEY(word)
);
CREATE TABLE IF NOT EXISTS title (
    id            INTEGER NOT NULL UNIQUE,
    name          TEXT UNIQUE,
    filter        INTEGER NOT NULL DEFAULT 1,
    PRIMARY KEY(id)
);
PRAGMA user_version = 20240905;
"""


def create_koreader_db(
    path: Path,
    rows: list[dict[str, Any]],
    wal: bool = False,
) -> Path:
    conn = sqlite3.connect(path)
    try:
        if wal:
            conn.execute("PRAGMA journal_mode=WAL;")
        conn.executescript(KOREADER_SCHEMA_20240905)
        for row in rows:
            title_id = None
            book = row.get("book")
            if book is not None:
                conn.execute("INSERT OR IGNORE INTO title (name) VALUES (?);", (book,))
                title_id = conn.execute(
                    "SELECT id FROM title WHERE name = ?;", (book,)
                ).fetchone()[0]
            create_time = row["create_time"]
            conn.execute(
                """
                INSERT INTO vocabulary
                    (word, title_id, create_time, review_time, due_time,
                     prev_context, next_context, highlight)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(word) DO UPDATE SET
                    title_id = excluded.title_id,
                    create_time = excluded.create_time,
                    prev_context = excluded.prev_context,
                    next_context = excluded.next_context,
                    highlight = excluded.highlight;
                """,
                (
                    row["word"],
                    title_id,
                    create_time,
                    create_time,
                    create_time + 300,
                    row.get("prev_context"),
                    row.get("next_context"),
                    row.get("highlight"),
                ),
            )
        conn.commit()
    finally:
        conn.close()
    return path


@pytest.fixture
def sample_rows() -> list[dict[str, Any]]:
    return [
        {
            "word": "ephemeral",
            "create_time": 1732998843,
            "prev_context": "The joy was",
            "next_context": ", gone by morning.",
            "highlight": "ephemeral",
            "book": "The Remains of the Day",
        },
        {
            "word": "laconic",
            "create_time": 1733000000,
            "prev_context": "He gave a",
            "next_context": "reply.",
            "highlight": None,
            "book": "Dune",
        },
    ]

from __future__ import annotations

import json
import sqlite3
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS cards (
    external_id  TEXT PRIMARY KEY,
    word         TEXT NOT NULL,
    content_hash TEXT NOT NULL,
    updated_at   REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS outbox (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    external_id     TEXT NOT NULL UNIQUE,
    op              TEXT NOT NULL CHECK(op IN ('upsert', 'delete')),
    payload         TEXT,
    attempts        INTEGER NOT NULL DEFAULT 0,
    next_attempt_at REAL NOT NULL DEFAULT 0,
    last_error      TEXT
);

CREATE TABLE IF NOT EXISTS book_language_cache (
    book_title TEXT PRIMARY KEY,
    found      INTEGER NOT NULL,
    language   TEXT,
    fetched_at REAL NOT NULL
);
"""


@dataclass(frozen=True)
class OutboxItem:
    id: int
    external_id: str
    op: str
    payload: dict[str, Any] | None
    attempts: int
    next_attempt_at: float
    last_error: str | None


class StateStore:
    def __init__(self, db_path: Path) -> None:
        self.db_path = db_path
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(self.db_path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA journal_mode=WAL;")
        self._conn.executescript(SCHEMA_SQL)
        self._conn.commit()

    def close(self) -> None:
        self._conn.close()

    def get_known_cards(self) -> dict[str, str]:
        """Return mapping of external_id -> content_hash."""
        rows = self._conn.execute("SELECT external_id, content_hash FROM cards;").fetchall()
        return {row["external_id"]: row["content_hash"] for row in rows}

    def clear_tracked_cards(self) -> int:
        """Delete all tracked card hashes so the next sync re-upserts every card."""
        with self._conn:
            cur = self._conn.execute("DELETE FROM cards;")
            return cur.rowcount

    def apply_diff(
        self,
        upserts: list[tuple[str, str, str, dict[str, Any]]],
        deletes: list[str],
        now: float | None = None,
    ) -> None:
        """Atomically update known cards and enqueue outbox operations."""
        ts = time.time() if now is None else now
        with self._conn:
            for external_id, word, content_hash, payload in upserts:
                self._conn.execute(
                    """
                    INSERT INTO cards (external_id, word, content_hash, updated_at)
                    VALUES (?, ?, ?, ?)
                    ON CONFLICT(external_id) DO UPDATE SET
                        word = excluded.word,
                        content_hash = excluded.content_hash,
                        updated_at = excluded.updated_at;
                    """,
                    (external_id, word, content_hash, ts),
                )
                self._conn.execute(
                    """
                    INSERT INTO outbox (external_id, op, payload, attempts, next_attempt_at, last_error)
                    VALUES (?, 'upsert', ?, 0, 0, NULL)
                    ON CONFLICT(external_id) DO UPDATE SET
                        op = 'upsert',
                        payload = excluded.payload,
                        attempts = 0,
                        next_attempt_at = 0,
                        last_error = NULL;
                    """,
                    (external_id, json.dumps(payload, ensure_ascii=False)),
                )

            for external_id in deletes:
                self._conn.execute("DELETE FROM cards WHERE external_id = ?;", (external_id,))
                self._conn.execute(
                    """
                    INSERT INTO outbox (external_id, op, payload, attempts, next_attempt_at, last_error)
                    VALUES (?, 'delete', NULL, 0, 0, NULL)
                    ON CONFLICT(external_id) DO UPDATE SET
                        op = 'delete',
                        payload = NULL,
                        attempts = 0,
                        next_attempt_at = 0,
                        last_error = NULL;
                    """,
                    (external_id,),
                )

    def get_due_outbox(self, now: float | None = None, limit: int = 100) -> list[OutboxItem]:
        ts = time.time() if now is None else now
        rows = self._conn.execute(
            """
            SELECT id, external_id, op, payload, attempts, next_attempt_at, last_error
            FROM outbox
            WHERE next_attempt_at <= ?
            ORDER BY id ASC
            LIMIT ?;
            """,
            (ts, limit),
        ).fetchall()
        return [
            OutboxItem(
                id=row["id"],
                external_id=row["external_id"],
                op=row["op"],
                payload=json.loads(row["payload"]) if row["payload"] else None,
                attempts=row["attempts"],
                next_attempt_at=row["next_attempt_at"],
                last_error=row["last_error"],
            )
            for row in rows
        ]

    def complete_outbox(self, item_id: int) -> None:
        with self._conn:
            self._conn.execute("DELETE FROM outbox WHERE id = ?;", (item_id,))

    def reschedule_outbox(
        self,
        item_id: int,
        attempts: int,
        next_attempt_at: float,
        last_error: str,
    ) -> None:
        with self._conn:
            self._conn.execute(
                """
                UPDATE outbox
                SET attempts = ?, next_attempt_at = ?, last_error = ?
                WHERE id = ?;
                """,
                (attempts, next_attempt_at, last_error, item_id),
            )

    def get_cached_book_language(
        self,
        normalized_title: str,
        miss_ttl_seconds: float,
        now: float | None = None,
    ) -> tuple[bool, str | None]:
        """Return (cache_hit, language). If cache_hit is False, caller should query Grimmory."""
        ts = time.time() if now is None else now
        row = self._conn.execute(
            "SELECT found, language, fetched_at FROM book_language_cache WHERE book_title = ?;",
            (normalized_title,),
        ).fetchone()
        if not row:
            return False, None
        found = bool(row["found"])
        if not found and (ts - float(row["fetched_at"])) >= miss_ttl_seconds:
            return False, None
        return True, row["language"]

    def cache_book_language(
        self,
        normalized_title: str,
        language: str | None,
        now: float | None = None,
    ) -> None:
        ts = time.time() if now is None else now
        with self._conn:
            self._conn.execute(
                """
                INSERT INTO book_language_cache (book_title, found, language, fetched_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(book_title) DO UPDATE SET
                    found = excluded.found,
                    language = excluded.language,
                    fetched_at = excluded.fetched_at;
                """,
                (normalized_title, 1 if language else 0, language, ts),
            )

    def get_status(self) -> dict[str, Any]:
        cards_count = self._conn.execute("SELECT COUNT(*) FROM cards;").fetchone()[0]
        outbox_rows = self._conn.execute(
            "SELECT external_id, op, attempts, last_error FROM outbox ORDER BY id ASC;"
        ).fetchall()
        book_lang_count = self._conn.execute(
            "SELECT COUNT(*) FROM book_language_cache;"
        ).fetchone()[0]
        return {
            "tracked_cards": cards_count,
            "pending_outbox": len(outbox_rows),
            "cached_book_languages": book_lang_count,
            "outbox_errors": [
                {
                    "external_id": r["external_id"],
                    "op": r["op"],
                    "attempts": r["attempts"],
                    "last_error": r["last_error"],
                }
                for r in outbox_rows
                if r["last_error"]
            ],
        }

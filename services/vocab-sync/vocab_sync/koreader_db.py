from __future__ import annotations

import logging
import shutil
import sqlite3
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

from .models import VocabEntry

logger = logging.getLogger(__name__)


class DatabaseNotReadyError(RuntimeError):
    """Raised when the KOReader vocabulary DB does not exist yet or is empty."""


class DatabaseCorruptError(RuntimeError):
    """Raised when the KOReader vocabulary DB cannot be read or lacks expected tables."""


def db_file_fingerprint(db_path: Path) -> str | None:
    """Return a size+mtime fingerprint for the DB and its optional -wal file."""
    if not db_path.exists():
        return None
    parts: list[str] = []
    for candidate in (db_path, Path(f"{db_path}-wal")):
        try:
            st = candidate.stat()
            parts.append(f"{st.st_size}:{st.st_mtime_ns}")
        except FileNotFoundError:
            parts.append("0:0")
    return "|".join(parts)


@contextmanager
def open_readonly_snapshot(
    source_path: Path,
    retries: int = 3,
    retry_delay: float = 0.5,
) -> Iterator[Path]:
    """Copy the SQLite DB (+ any WAL/SHM sidecars) to a temp dir and validate it.

    Copying first ensures we never write to the WebDAV volume (which is mounted
    read-only) while still supporting WAL-mode SQLite databases cleanly.
    """
    if not source_path.exists() or source_path.stat().st_size == 0:
        raise DatabaseNotReadyError(f"KOReader DB not ready: {source_path}")

    last_error: Exception | None = None
    for attempt in range(1, retries + 1):
        tmp_dir = Path(tempfile.mkdtemp(prefix="vocab-sync-snap-"))
        copied_db = tmp_dir / source_path.name
        clean_db = tmp_dir / "snapshot.sqlite3"
        try:
            shutil.copy2(source_path, copied_db)
            for suffix in ("-wal", "-shm"):
                sidecar = Path(f"{source_path}{suffix}")
                if sidecar.exists():
                    shutil.copy2(sidecar, Path(f"{copied_db}{suffix}"))

            src_conn = sqlite3.connect(copied_db)
            try:
                dst_conn = sqlite3.connect(clean_db)
                try:
                    src_conn.backup(dst_conn)
                    check = dst_conn.execute("PRAGMA quick_check;").fetchone()
                    if not check or check[0] != "ok":
                        raise DatabaseCorruptError(f"SQLite quick_check failed: {check}")
                finally:
                    dst_conn.close()
            finally:
                src_conn.close()

            try:
                yield clean_db
            finally:
                shutil.rmtree(tmp_dir, ignore_errors=True)
            return
        except (sqlite3.Error, OSError, DatabaseCorruptError) as exc:
            shutil.rmtree(tmp_dir, ignore_errors=True)
            last_error = exc
            if attempt < retries:
                logger.warning(
                    "Snapshot attempt %d/%d failed (%s); retrying in %.1fs",
                    attempt,
                    retries,
                    exc,
                    retry_delay,
                )
                time.sleep(retry_delay)

    raise DatabaseCorruptError(f"Failed to snapshot {source_path}: {last_error}") from last_error


def read_words(db_path: Path) -> list[VocabEntry]:
    """Read vocabulary entries from a KOReader vocabulary_builder.sqlite3 file."""
    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    try:
        tables = {
            row["name"]
            for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table';")
        }
        if "vocabulary" not in tables:
            raise DatabaseCorruptError("Missing 'vocabulary' table in KOReader DB")

        vocab_cols = {
            row["name"] for row in conn.execute("PRAGMA table_info(vocabulary);")
        }
        has_title_table = "title" in tables and "title_id" in vocab_cols
        has_book_title_col = "book_title" in vocab_cols

        prev_expr = "v.prev_context" if "prev_context" in vocab_cols else "NULL"
        next_expr = "v.next_context" if "next_context" in vocab_cols else "NULL"
        highlight_expr = "v.highlight" if "highlight" in vocab_cols else "NULL"

        if has_title_table:
            book_expr = "t.name"
            join_clause = "LEFT JOIN title t ON t.id = v.title_id"
        elif has_book_title_col:
            book_expr = "v.book_title"
            join_clause = ""
        else:
            book_expr = "NULL"
            join_clause = ""

        sql = f"""
            SELECT
                v.word AS word,
                v.create_time AS create_time,
                {prev_expr} AS prev_context,
                {next_expr} AS next_context,
                {highlight_expr} AS highlight,
                {book_expr} AS book
            FROM vocabulary v
            {join_clause}
            ORDER BY v.create_time ASC, v.word ASC;
        """
        rows = conn.execute(sql).fetchall()
        entries: list[VocabEntry] = []
        for row in rows:
            word = (row["word"] or "").strip()
            if not word:
                continue
            entries.append(
                VocabEntry(
                    word=word,
                    create_time=int(row["create_time"]),
                    prev_context=row["prev_context"],
                    next_context=row["next_context"],
                    highlight=row["highlight"],
                    book=row["book"],
                )
            )
        return entries
    except sqlite3.Error as exc:
        raise DatabaseCorruptError(f"Failed reading KOReader DB: {exc}") from exc
    finally:
        conn.close()

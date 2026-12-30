from __future__ import annotations

import hashlib
import sqlite3
from pathlib import Path

import pytest

from vocab_sync.koreader_db import (
    DatabaseCorruptError,
    DatabaseNotReadyError,
    open_readonly_snapshot,
    read_words,
)
from tests.conftest import create_koreader_db


def test_read_words_current_schema(tmp_path: Path, sample_rows):
    db_path = create_koreader_db(tmp_path / "vocabulary_builder.sqlite3", sample_rows)
    before_bytes = db_path.read_bytes()

    with open_readonly_snapshot(db_path) as snap:
        entries = read_words(snap)

    assert len(entries) == 2
    assert entries[0].word == "ephemeral"
    assert entries[0].book == "The Remains of the Day"
    assert entries[0].prev_context == "The joy was"
    assert entries[0].next_context == ", gone by morning."
    assert entries[1].word == "laconic"
    assert entries[1].book == "Dune"
    # Read-only guarantee: source file byte-identical
    assert hashlib.sha256(db_path.read_bytes()).hexdigest() == hashlib.sha256(before_bytes).hexdigest()


def test_snapshot_reads_wal_mode_db_without_mutating_source(tmp_path: Path, sample_rows):
    db_path = create_koreader_db(tmp_path / "vocabulary_builder.sqlite3", sample_rows, wal=True)
    # Keep an open writer that leaves uncheckpointed data in -wal
    conn = sqlite3.connect(db_path)
    try:
        conn.execute(
            """
            INSERT INTO vocabulary (word, title_id, create_time, due_time)
            VALUES ('sonder', NULL, 1733001000, 1733001300);
            """
        )
        conn.commit()
        with open_readonly_snapshot(db_path) as snap:
            entries = read_words(snap)
    finally:
        conn.close()

    assert [e.word for e in entries] == ["ephemeral", "laconic", "sonder"]


def test_read_words_legacy_schema(tmp_path: Path):
    db_path = tmp_path / "legacy.sqlite3"
    conn = sqlite3.connect(db_path)
    conn.executescript(
        """
        CREATE TABLE vocabulary (
            word TEXT PRIMARY KEY,
            book_title TEXT,
            create_time INTEGER NOT NULL,
            due_time INTEGER NOT NULL
        );
        INSERT INTO vocabulary (word, book_title, create_time, due_time)
        VALUES ('perspicacious', 'Old Book', 1700000000, 1700000300);
        """
    )
    conn.close()

    with open_readonly_snapshot(db_path) as snap:
        entries = read_words(snap)

    assert len(entries) == 1
    assert entries[0].word == "perspicacious"
    assert entries[0].book == "Old Book"
    assert entries[0].prev_context is None
    assert entries[0].highlight is None


def test_missing_db_raises_not_ready(tmp_path: Path):
    with pytest.raises(DatabaseNotReadyError):
        with open_readonly_snapshot(tmp_path / "missing.sqlite3"):
            pass


def test_corrupt_db_raises_error(tmp_path: Path):
    bad = tmp_path / "corrupt.sqlite3"
    bad.write_bytes(b"not a valid sqlite file at all")
    with pytest.raises(DatabaseCorruptError):
        with open_readonly_snapshot(bad, retries=1, retry_delay=0):
            pass


def test_missing_vocabulary_table_raises_corrupt(tmp_path: Path):
    empty_db = tmp_path / "other.sqlite3"
    conn = sqlite3.connect(empty_db)
    conn.execute("CREATE TABLE unrelated (id INTEGER);")
    conn.close()

    with open_readonly_snapshot(empty_db) as snap:
        with pytest.raises(DatabaseCorruptError):
            read_words(snap)

from __future__ import annotations

import json
from pathlib import Path

from highlights_sync.syncer import HighlightsSyncer


def test_syncer_routes_lighten_invert_and_skips_underscore(tmp_path: Path):
    source_dir = tmp_path / "source"
    vault_dir = tmp_path / "vault"
    source_dir.mkdir()

    book_json = source_dir / "book1.json"
    book_json.write_text(
        json.dumps(
            {
                "book_id": "book1",
                "title": "Die with Zero",
                "author": "Bill Perkins",
                "language": "en",
                "updated_at": "2026-12-06 19:00:00",
                "highlights": [
                    {
                        "text": "Invest in experiences.",
                        "note": "Remember this!",
                        "chapter": "Chapter 1",
                        "page": 12,
                        "datetime": "2026-12-06 18:00:00",
                        "drawer": "lighten",
                    },
                    {
                        "text": "rake me over the coals",
                        "chapter": "Chapter 1",
                        "page": 15,
                        "datetime": "2026-12-06 18:10:00",
                        "drawer": "underscore",
                    },
                    {
                        "text": "Memory dividends concept",
                        "chapter": "Chapter 2",
                        "page": 45,
                        "datetime": "2026-12-06 18:30:00",
                        "drawer": "invert",
                    },
                ],
            }
        ),
        encoding="utf-8",
    )

    syncer = HighlightsSyncer(source_dir=source_dir, vault_dir=vault_dir, metadata_lookup=None)
    res1 = syncer.sync_all()
    assert res1.books_processed == 1
    assert res1.files_written == 2  # Die with Zero.md + Rabbit Hole.md
    assert res1.files_removed == 0

    book_note = vault_dir / "Exlibris" / "Die with Zero.md"
    rh_note = vault_dir / "Exlibris" / "_rabbit_hole.md"
    assert book_note.exists()
    assert rh_note.exists()

    book_text = book_note.read_text(encoding="utf-8")
    assert "## Chapter 1" in book_text
    assert "> Invest in experiences." in book_text
    assert "**Note:** Remember this!" in book_text
    # Nook (underscore) and Rabbit Hole (invert) must NOT appear in the book quote note
    assert "rake me over the coals" not in book_text
    assert "Memory dividends concept" not in book_text

    rh_text = rh_note.read_text(encoding="utf-8")
    assert "## [[Die with Zero]]" in rh_text
    assert "- [ ] Memory dividends concept *(06/12/2026 · p. 45)*" in rh_text
    assert "rake me over the coals" not in rh_text

    # Second run skips unchanged JSON
    res2 = syncer.sync_all()
    assert res2.books_processed == 0


def test_koreader_sync_preserves_unmanaged_clippings_for_same_book(tmp_path: Path):
    from highlights_sync.models import BookHighlights, Highlight

    source_dir = tmp_path / "source"
    vault_dir = tmp_path / "vault"
    source_dir.mkdir()

    syncer = HighlightsSyncer(source_dir=source_dir, vault_dir=vault_dir, metadata_lookup=None)

    # 1. Static My Clippings import (managed=False -> no start/end markers)
    clippings_book = BookHighlights(
        book_id="die-with-zero",
        title="Die with Zero",
        author="Bill Perkins",
        language=None,
        updated_at="08/12/2026",
        highlights=[
            Highlight(
                text="Old Kindle clipping quote that must never be lost.",
                chapter="Highlights",
                datetime="2024-05-01 10:00:00",
            )
        ],
    )
    written, _ = syncer.sync_book(clippings_book, managed=False)
    assert written == 1
    book_note = vault_dir / "Exlibris" / "Die with Zero.md"
    initial_text = book_note.read_text(encoding="utf-8")
    assert "<!-- exlibris:highlights:start -->" not in initial_text
    assert "Old Kindle clipping quote that must never be lost." in initial_text

    # 2. Later KOReader sync for the same book title preserves clippings below managed block
    (source_dir / "book1.json").write_text(
        json.dumps(
            {
                "book_id": "book1",
                "title": "Die with Zero",
                "author": "Bill Perkins",
                "language": "en",
                "updated_at": "2026-12-08 12:00:00",
                "highlights": [
                    {
                        "text": "New KOReader highlight.",
                        "chapter": "Chapter 1",
                        "page": 10,
                        "datetime": "2026-12-08 11:00:00",
                        "drawer": "lighten",
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    res = syncer.sync_all()
    assert res.books_processed == 1
    merged_text = book_note.read_text(encoding="utf-8")
    assert "<!-- exlibris:highlights:start -->" in merged_text
    assert "> New KOReader highlight." in merged_text
    assert "> Old Kindle clipping quote that must never be lost." in merged_text
    assert merged_text.index("New KOReader highlight.") < merged_text.index("Old Kindle clipping quote")


def test_syncer_renders_status_started_at_and_finished_at(tmp_path: Path):
    source_dir = tmp_path / "source"
    vault_dir = tmp_path / "vault"
    source_dir.mkdir()

    (source_dir / "complete.json").write_text(
        json.dumps(
            {
                "book_id": "complete1",
                "title": "Completed Book",
                "author": "Author Name",
                "language": "en",
                "pages": 324,
                "status": "complete",
                "started_at": "2026-11-14 09:30:00",
                "finished_at": "2026-12-07",
                "reading_time_seconds": 22800,
                "updated_at": "2026-12-08 12:00:00",
                "highlights": [
                    {
                        "text": "Great quote.",
                        "chapter": "Ch 1",
                        "datetime": "2026-11-20 10:00:00",
                        "drawer": "lighten",
                    }
                ],
            }
        ),
        encoding="utf-8",
    )

    syncer = HighlightsSyncer(
        source_dir=source_dir,
        vault_dir=vault_dir,
        metadata_lookup=lambda t, a: (2020, ["Biography & Autobiography", "Memoirs"]),
    )
    syncer.sync_all()

    text = (vault_dir / "Exlibris" / "Completed Book.md").read_text(encoding="utf-8")
    assert "year: 2020" in text
    assert 'category: "non-fiction"' in text
    assert "pages: 324" in text
    assert 'status: "complete"' in text
    assert 'started_at: "14/11/2026"' in text
    assert 'finished_at: "07/12/2026"' in text
    assert 'reading_time: "6h 20m"' in text
    assert 'updated_at: "08/12/2026"' in text



from __future__ import annotations

import json
from pathlib import Path
from urllib.parse import quote

import httpx
import respx

from vocab_sync.app_client import AppClient
from vocab_sync.clippings import parse_short_clippings
from vocab_sync.highlights_reader import read_nook_highlights
from vocab_sync.models import external_id_for_word
from vocab_sync.pipeline import VocabSyncPipeline
from vocab_sync.state import StateStore
from tests.conftest import create_koreader_db


def test_read_nook_highlights_filters_by_underscore_drawer_regardless_of_word_count(tmp_path: Path):
    hl_dir = tmp_path / "highlights"
    hl_dir.mkdir()
    (hl_dir / "book1.json").write_text(
        json.dumps(
            {
                "book_id": "book1",
                "title": "Die with Zero",
                "language": "en",
                "updated_at": "2026-12-07T10:00:00Z",
                "highlights": [
                    {
                        "text": "rake me over the coals",
                        "drawer": "underscore",
                        "datetime": "2026-12-07 09:00:00",
                        "prev_context": "She was going to",
                        "next_context": "for missing the deadline.",
                    },
                    {
                        "text": "short quote",
                        "drawer": "lighten",
                        "datetime": "2026-12-07 09:05:00",
                    },
                    {
                        "text": "This longer quote should also be excluded.",
                        "drawer": "lighten",
                        "datetime": "2026-12-07 09:10:00",
                    },
                ],
            }
        ),
        encoding="utf-8",
    )

    entries = read_nook_highlights(hl_dir, drawer="underscore")
    assert len(entries) == 1
    assert entries[0].word == "rake me over the coals"
    assert entries[0].prev_context == "She was going to"
    assert entries[0].next_context == "for missing the deadline."
    assert entries[0].language == "en"


@respx.mock
def test_pipeline_merges_nook_underscore_highlights_and_dedups_against_vocab_builder(
    tmp_path: Path, sample_rows
):
    db_path = create_koreader_db(tmp_path / "vocabulary_builder.sqlite3", sample_rows[:1])
    hl_dir = tmp_path / "highlights"
    hl_dir.mkdir()
    (hl_dir / "book1.json").write_text(
        json.dumps(
            {
                "book_id": "book1",
                "title": "Die with Zero",
                "language": "en",
                "highlights": [
                    # Duplicate of vocab builder word -> vocab builder wins, only 1 card sent
                    {"text": "ephemeral", "drawer": "underscore", "datetime": "2026-12-07 08:00:00"},
                    # Multi-word idiom marked with Nook (underscore) -> sent with context
                    {
                        "text": "rake me over the coals",
                        "drawer": "underscore",
                        "datetime": "2026-12-07 09:00:00",
                        "prev_context": "He would",
                        "next_context": "tomorrow.",
                    },
                    # Regular Quote (lighten), even if short -> excluded from Nook
                    {"text": "stay hungry", "drawer": "lighten", "datetime": "2026-12-07 09:30:00"},
                ],
            }
        ),
        encoding="utf-8",
    )

    state = StateStore(tmp_path / "state.sqlite3")
    app_client = AppClient(base_url="http://nook.lan/api", token="tok")
    pipeline = VocabSyncPipeline(
        vocab_db_path=db_path,
        state=state,
        app_client=app_client,
        highlights_dir=hl_dir,
        sync_nook_highlights=True,
        nook_highlight_drawer="underscore",
    )

    eph_id = external_id_for_word("ephemeral")
    idiom_id = external_id_for_word("rake me over the coals")
    put_eph = respx.put(f"http://nook.lan/api/cards/{quote(eph_id, safe='')}").mock(
        return_value=httpx.Response(201)
    )
    put_idiom = respx.put(f"http://nook.lan/api/cards/{quote(idiom_id, safe='')}").mock(
        return_value=httpx.Response(201)
    )

    try:
        s, f = pipeline.run_once(force_db=True)
    finally:
        app_client.close()
        state.close()

    assert s.enqueued_upserts == 2
    assert f.delivered == 2
    assert put_eph.call_count == 1
    assert put_idiom.call_count == 1
    idiom_body = json.loads(put_idiom.calls[0].request.content.decode("utf-8"))
    assert idiom_body["word"] == "rake me over the coals"
    assert idiom_body["language"] == "en"
    assert idiom_body["context"]["sentence"] == "He would rake me over the coals tomorrow."
    assert "definition" not in idiom_body


def test_parse_short_clippings_english_and_portuguese(tmp_path: Path):
    clippings = tmp_path / "My Clippings.txt"
    clippings.write_text(
        "\ufeffDie with Zero (Bill Perkins)\n"
        "- Your Highlight on page 14 | Location 210-211 | Added on Monday, December 25, 2000 10:15:30 PM\n\n"
        "red herring\n"
        "==========\n"
        "Die with Zero (Bill Perkins)\n"
        "- Your Highlight on page 15 | Location 230-240 | Added on Monday, December 25, 2000 10:20:00 PM\n\n"
        "This is a longer sentence that should not be treated as vocab.\n"
        "==========\n"
        "Todo Dia a Mesma Noite (Daniela Arbex)\n"
        "- Seu destaque na página 30 | Posição 410-411 | Adicionado: terça-feira, 26 de dezembro de 2000 14:05:00\n\n"
        "dar um jeito\n"
        "==========\n",
        encoding="utf-8",
    )

    entries = parse_short_clippings(clippings, max_words=3)
    assert [e.word for e in entries] == ["red herring", "dar um jeito"]
    assert entries[0].book == "Die with Zero"
    assert entries[1].book == "Todo Dia a Mesma Noite"
    assert entries[0].create_time > 0
    assert entries[1].create_time > entries[0].create_time

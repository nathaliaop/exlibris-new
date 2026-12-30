from __future__ import annotations

from vocab_sync.diff import compute_diff
from vocab_sync.models import (
    VocabEntry,
    build_card_payload,
    content_hash_for_entry,
    external_id_for_word,
)


def test_external_id_uses_sha256_of_normalized_word():
    id1 = external_id_for_word("Ephemeral")
    id2 = external_id_for_word("  ephemeral  ")
    assert id1 == id2
    assert id1.startswith("koreader:")
    assert len(id1) == len("koreader:") + 64


def test_diff_backfill_update_and_delete():
    e1 = VocabEntry(word="ephemeral", create_time=100, prev_context="a", next_context="b", book="Book 1")
    e2 = VocabEntry(word="laconic", create_time=200, book="Book 1")

    d1 = compute_diff([e1, e2], known_cards={})
    assert len(d1.upserts) == 2
    assert d1.deletes == []

    known = {u.external_id: u.content_hash for u in d1.upserts}

    d2 = compute_diff([e1, e2], known_cards=known)
    assert d2.upserts == []
    assert d2.deletes == []

    e1_relookup = VocabEntry(
        word="ephemeral",
        create_time=300,
        prev_context="New context",
        next_context="here.",
        book="Book 2",
    )
    e3 = VocabEntry(word="sonder", create_time=350, book="Book 2")

    d3 = compute_diff([e1_relookup, e3], known_cards=known)
    upsert_ids = {u.external_id for u in d3.upserts}
    assert upsert_ids == {external_id_for_word("ephemeral"), external_id_for_word("sonder")}
    assert d3.deletes == [external_id_for_word("laconic")]
    assert content_hash_for_entry(e1_relookup) != content_hash_for_entry(e1)


def test_build_card_payload_omits_definitions_phonetic_and_unknown_language():
    entry = VocabEntry(
        word="ephemeral",
        create_time=1732998843,
        prev_context="The joy was",
        next_context=", gone by morning.",
        highlight="ephemeral",
        book="The Remains of the Day",
    )
    payload = build_card_payload(entry)
    assert "language" not in payload
    assert "definition" not in payload
    assert "definitions" not in payload
    assert "phonetic" not in payload
    assert payload == {
        "external_id": external_id_for_word("ephemeral"),
        "word": "ephemeral",
        "context": {
            "before": "The joy was",
            "highlight": "ephemeral",
            "after": ", gone by morning.",
            "sentence": "The joy was ephemeral, gone by morning.",
        },
        "book": "The Remains of the Day",
        "looked_up_at": "2024-11-30T20:34:03Z",
        "source": "koreader",
    }


def test_build_card_payload_includes_bcp47_language_when_known():
    entry = VocabEntry(word="saudade", create_time=1732998843, language="pt_br")
    payload = build_card_payload(entry)
    assert payload["language"] == "pt-BR"
    assert "definition" not in payload

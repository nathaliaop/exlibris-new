from __future__ import annotations

from dataclasses import dataclass

from .models import VocabEntry, content_hash_for_entry, external_id_for_word


@dataclass(frozen=True)
class UpsertCandidate:
    external_id: str
    entry: VocabEntry
    content_hash: str


@dataclass(frozen=True)
class DiffResult:
    upserts: list[UpsertCandidate]
    deletes: list[str]


def compute_diff(
    entries: list[VocabEntry],
    known_cards: dict[str, str],
) -> DiffResult:
    """Compare current KOReader entries against known_cards (external_id -> content_hash)."""
    current_by_id: dict[str, VocabEntry] = {}
    for entry in entries:
        ext_id = external_id_for_word(entry.word)
        existing = current_by_id.get(ext_id)
        if existing is None or entry.create_time >= existing.create_time:
            current_by_id[ext_id] = entry

    upserts: list[UpsertCandidate] = []
    for ext_id, entry in current_by_id.items():
        chash = content_hash_for_entry(entry)
        if known_cards.get(ext_id) != chash:
            upserts.append(UpsertCandidate(external_id=ext_id, entry=entry, content_hash=chash))

    deletes = sorted(ext_id for ext_id in known_cards if ext_id not in current_by_id)
    return DiffResult(upserts=upserts, deletes=deletes)

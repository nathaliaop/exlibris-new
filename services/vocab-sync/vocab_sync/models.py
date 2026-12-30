from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any


@dataclass(frozen=True)
class VocabEntry:
    word: str
    create_time: int
    prev_context: str | None = None
    next_context: str | None = None
    highlight: str | None = None
    book: str | None = None
    language: str | None = None


def normalize_word(word: str) -> str:
    return word.strip().lower()


def external_id_for_word(word: str) -> str:
    digest = hashlib.sha256(normalize_word(word).encode("utf-8")).hexdigest()
    return f"koreader:{digest}"


def _clean_text(value: str | None) -> str | None:
    if value is None:
        return None
    stripped = value.strip()
    return stripped if stripped else None


def _join_context_sentence(
    before: str | None,
    highlight: str,
    after: str | None,
) -> str:
    parts: list[str] = []
    if before:
        parts.append(before.rstrip())
    parts.append(highlight.strip())
    sentence = " ".join(p for p in parts if p)
    if after:
        after_clean = after.lstrip()
        if after_clean and after_clean[0] in ",.;:!?)]}\"'":
            sentence = f"{sentence}{after_clean}"
        elif after_clean:
            sentence = f"{sentence} {after_clean}"
    return sentence.strip()


def build_context(entry: VocabEntry) -> dict[str, str | None] | None:
    before = _clean_text(entry.prev_context)
    after = _clean_text(entry.next_context)
    highlight_raw = _clean_text(entry.highlight)

    if before is None and after is None and highlight_raw is None:
        return None

    highlight = highlight_raw or entry.word.strip()
    sentence = _join_context_sentence(before, highlight, after)
    return {
        "before": before,
        "highlight": highlight,
        "after": after,
        "sentence": sentence,
    }


def format_utc_timestamp(unix_ts: int) -> str:
    return datetime.fromtimestamp(unix_ts, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def normalize_language_tag(value: str | None) -> str | None:
    """Normalize a BCP 47 / ISO 639-1 language tag (e.g. 'en', 'pt', 'pt-BR')."""
    cleaned = _clean_text(value)
    if not cleaned:
        return None
    parts = cleaned.replace("_", "-").split("-")
    normalized = [parts[0].lower()]
    for subtag in parts[1:]:
        if len(subtag) == 2 and subtag.isalpha():
            normalized.append(subtag.upper())
        elif len(subtag) == 4 and subtag.isalpha():
            normalized.append(subtag.capitalize())
        else:
            normalized.append(subtag.lower())
    return "-".join(normalized)


def content_hash_for_entry(entry: VocabEntry) -> str:
    canonical = json.dumps(
        {
            "word": entry.word.strip(),
            "create_time": entry.create_time,
            "prev_context": _clean_text(entry.prev_context),
            "next_context": _clean_text(entry.next_context),
            "highlight": _clean_text(entry.highlight),
            "book": _clean_text(entry.book),
            "language": normalize_language_tag(entry.language),
        },
        sort_keys=True,
        ensure_ascii=False,
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def build_card_payload(entry: VocabEntry) -> dict[str, Any]:
    """Build the PUT /cards/{external_id} payload.

    Definitions and phonetics are owned by the flashcard app (Nook) and omitted here.
    Language is included only when deterministically known.
    """
    payload: dict[str, Any] = {
        "external_id": external_id_for_word(entry.word),
        "word": entry.word.strip(),
        "context": build_context(entry),
        "book": _clean_text(entry.book),
        "looked_up_at": format_utc_timestamp(entry.create_time),
        "source": "koreader",
    }
    lang = normalize_language_tag(entry.language)
    if lang is not None:
        payload["language"] = lang
    return payload

from __future__ import annotations

import re
import unicodedata
from datetime import datetime, timezone
from pathlib import Path

from .highlights_reader import word_count
from .models import VocabEntry

_SEPARATOR = "=========="
_EDGE_PUNCT = " \t\r\n.,;:!?\"'“”‘’()[]{}—–-…«»"

_PT_MONTHS: dict[str, int] = {
    "janeiro": 1,
    "fevereiro": 2,
    "março": 3,
    "marco": 3,
    "abril": 4,
    "maio": 5,
    "junho": 6,
    "julho": 7,
    "agosto": 8,
    "setembro": 9,
    "outubro": 10,
    "novembro": 11,
    "dezembro": 12,
}


def _nfc(text: str) -> str:
    return unicodedata.normalize("NFC", text)


def _clean_vocab_text(text: str) -> str:
    cleaned = _nfc(text).strip(_EDGE_PUNCT).strip()
    return re.sub(r"\s+", " ", cleaned)


def _parse_title_and_author(line: str) -> tuple[str, str | None]:
    cleaned = _nfc(line.lstrip("\ufeff")).strip()
    match = re.match(r"^(.*?)\s*\(([^()]+)\)\s*$", cleaned)
    if match:
        author = match.group(2).strip()
        if author.lower() == "unknown":
            author = None
        return match.group(1).strip(), author
    return cleaned, None


def _parse_location_range(meta_line: str) -> tuple[int, int] | None:
    match = re.search(r"(?:location|posição|posicao)\s+(\d+)(?:-(\d+))?", meta_line, re.IGNORECASE)
    if not match:
        return None
    start = int(match.group(1))
    end = int(match.group(2)) if match.group(2) else start
    return start, end


def _parse_clipping_timestamp(meta_line: str) -> int:
    en_match = re.search(r"Added on\s+(?:[A-Za-z]+,\s*)?(.+)$", meta_line)
    if en_match:
        raw = en_match.group(1).strip()
        for fmt in (
            "%B %d, %Y %I:%M:%S %p",
            "%B %d, %Y %H:%M:%S",
            "%d %B %Y %H:%M:%S",
            "%d %B %Y %I:%M:%S %p",
            "%b %d, %Y %I:%M:%S %p",
        ):
            try:
                return int(datetime.strptime(raw, fmt).replace(tzinfo=timezone.utc).timestamp())
            except ValueError:
                continue

    pt_match = re.search(
        r"(\d{1,2})\s+de\s+([A-Za-zçÇ]+)\s+de\s+(\d{4})\s+(\d{1,2}):(\d{2})(?::(\d{2}))?",
        meta_line,
        re.IGNORECASE,
    )
    if pt_match:
        day, month_name, year, hour, minute, sec = pt_match.groups()
        month = _PT_MONTHS.get(month_name.lower())
        if month:
            dt = datetime(
                int(year),
                month,
                int(day),
                int(hour),
                int(minute),
                int(sec or 0),
                tzinfo=timezone.utc,
            )
            return int(dt.timestamp())

    return 0


def _is_highlight_meta(meta_line: str) -> bool:
    low = meta_line.lower()
    return "highlight" in low or "destaque" in low or "sublinhado" in low


def _locations_overlap(a: tuple[int, int] | None, b: tuple[int, int] | None) -> bool:
    if a is None or b is None:
        return False
    return a[0] <= b[1] and b[0] <= a[1]


def _is_drag_readjustment(prev_text: str, new_text: str) -> bool:
    """True only when two overlapping-location highlights look like a drag edit of the same phrase."""
    a = prev_text.strip().lower()
    b = new_text.strip().lower()
    if a == b:
        return True
    # Only collapse multi-word drag adjustments where one phrase is a substring of the other
    # (keeps distinct single words like 'thimble' and 'thimbleful' in the same paragraph).
    if word_count(a) >= 2 and word_count(b) >= 2:
        return a in b or b in a
    return False


def parse_short_clippings(path: Path, max_words: int = 3) -> list[VocabEntry]:
    """Parse short highlights (1..max_words words) from a Kindle My Clippings.txt file.

    Deduplicates intermediate Kindle drag-adjustments at overlapping locations
    (keeping the final highlight) and strips leading/trailing punctuation.
    """
    content = path.read_text(encoding="utf-8-sig", errors="replace")
    blocks = content.split(_SEPARATOR)

    per_book: dict[str, list[dict]] = {}
    for block in blocks:
        lines = [line.strip() for line in block.strip().splitlines() if line.strip()]
        if len(lines) < 3:
            continue
        title, _author = _parse_title_and_author(lines[0])
        meta_line = lines[1]
        if not _is_highlight_meta(meta_line):
            continue

        raw_body = _nfc(" ".join(lines[2:])).strip()
        if not raw_body:
            continue

        loc = _parse_location_range(meta_line)
        ts = _parse_clipping_timestamp(meta_line)
        book_key = title.lower()
        bucket = per_book.setdefault(book_key, [])

        if bucket and _locations_overlap(bucket[-1]["loc"], loc) and _is_drag_readjustment(bucket[-1]["body"], raw_body):
            bucket[-1] = {"title": title, "body": raw_body, "loc": loc, "ts": ts}
        else:
            bucket.append({"title": title, "body": raw_body, "loc": loc, "ts": ts})

    entries_by_key: dict[str, VocabEntry] = {}
    for bucket in per_book.values():
        for rec in bucket:
            body = _clean_vocab_text(rec["body"])
            if not body:
                continue
            wc = word_count(body)
            if wc < 1 or wc > max_words:
                continue

            key = body.lower()
            existing = entries_by_key.get(key)
            if existing is None or rec["ts"] >= existing.create_time:
                entries_by_key[key] = VocabEntry(
                    word=body,
                    create_time=rec["ts"],
                    book=rec["title"] or None,
                )

    return sorted(entries_by_key.values(), key=lambda e: (e.create_time, e.word.lower()))

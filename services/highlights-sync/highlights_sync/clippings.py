from __future__ import annotations

import re
import unicodedata
from collections import OrderedDict
from datetime import datetime, timezone
from pathlib import Path

from .models import BookHighlights, Highlight, earliest_highlight_date, latest_highlight_date

_SEPARATOR = "=========="
_WORD_RE = re.compile(r"\S+")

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


def _word_count(text: str) -> int:
    return len(_WORD_RE.findall(text.strip()))


def _parse_title_and_author(line: str) -> tuple[str, str | None]:
    cleaned = _nfc(line.lstrip("\ufeff")).strip()
    match = re.match(r"^(.*?)\s*\(([^()]+)\)\s*$", cleaned)
    if match:
        author = match.group(2).strip()
        if author.lower() == "unknown":
            author = None
        return match.group(1).strip(), author
    return cleaned, None


def _parse_page(meta_line: str) -> int | None:
    match = re.search(r"(?:page|página|pagina)\s+(\d+)", meta_line, re.IGNORECASE)
    return int(match.group(1)) if match else None


def _parse_location_range(meta_line: str) -> tuple[int, int] | None:
    match = re.search(r"(?:location|posição|posicao)\s+(\d+)(?:-(\d+))?", meta_line, re.IGNORECASE)
    if not match:
        return None
    start = int(match.group(1))
    end = int(match.group(2)) if match.group(2) else start
    return start, end


def _locations_overlap(a: tuple[int, int] | None, b: tuple[int, int] | None) -> bool:
    if a is None or b is None:
        return False
    return a[0] <= b[1] and b[0] <= a[1]


def _is_drag_readjustment(prev_text: str, new_text: str) -> bool:
    a = prev_text.strip().lower()
    b = new_text.strip().lower()
    if a == b:
        return True
    if _word_count(a) >= 2 and _word_count(b) >= 2:
        return a in b or b in a
    return False


def _parse_date_iso(meta_line: str) -> str | None:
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
                return datetime.strptime(raw, fmt).strftime("%Y-%m-%d %H:%M:%S")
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
            dt = datetime(int(year), month, int(day), int(hour), int(minute), int(sec or 0))
            return dt.strftime("%Y-%m-%d %H:%M:%S")

    return None


def _entry_kind(meta_line: str) -> str | None:
    low = meta_line.lower()
    if "highlight" in low or "destaque" in low or "sublinhado" in low:
        return "highlight"
    if "note" in low or "nota" in low:
        return "note"
    return None


def parse_clippings_for_obsidian(
    path: Path,
    exclude_max_words: int = 3,
) -> list[BookHighlights]:
    """Parse Kindle My Clippings.txt into BookHighlights for Obsidian.

    - Collapses intermediate Kindle drag-adjustments at overlapping locations.
    - Pairs Kindle notes with their matching highlight (same book + overlapping location/page).
    - Excludes short highlights (<= exclude_max_words) without a personal note,
      since those go to Nook as vocabulary cards instead.
    """
    content = path.read_text(encoding="utf-8-sig", errors="replace")
    blocks = content.split(_SEPARATOR)

    books_raw: OrderedDict[str, dict] = OrderedDict()

    for block in blocks:
        lines = [line.strip() for line in block.strip().splitlines() if line.strip()]
        if len(lines) < 3:
            continue
        title, author = _parse_title_and_author(lines[0])
        meta_line = lines[1]
        kind = _entry_kind(meta_line)
        if not kind:
            continue

        body = _nfc("\n".join(lines[2:])).strip()
        if not body:
            continue

        page = _parse_page(meta_line)
        loc = _parse_location_range(meta_line)
        dt_str = _parse_date_iso(meta_line)

        book_key = title.lower()
        book_bucket = books_raw.setdefault(
            book_key,
            {"title": title, "author": author, "highlights": [], "notes": []},
        )
        if not book_bucket["author"] and author:
            book_bucket["author"] = author

        record = {
            "text": body,
            "page": page,
            "loc": loc,
            "datetime": dt_str,
            "note": None,
        }
        if kind == "highlight":
            hls = book_bucket["highlights"]
            if hls and _locations_overlap(hls[-1]["loc"], loc) and _is_drag_readjustment(hls[-1]["text"], body):
                hls[-1] = record
            else:
                hls.append(record)
        else:
            book_bucket["notes"].append(record)

    today_dmy = datetime.now(tz=timezone.utc).strftime("%d/%m/%Y")
    books: list[BookHighlights] = []

    for bucket in books_raw.values():
        orphan_notes: list[dict] = []
        for note in bucket["notes"]:
            matched = None
            n_loc = note["loc"]
            for hl in reversed(bucket["highlights"]):
                h_loc = hl["loc"]
                if n_loc and h_loc and h_loc[0] <= n_loc[0] <= h_loc[1] + 5:
                    matched = hl
                    break
            if matched is None and note["page"] is not None:
                for hl in reversed(bucket["highlights"]):
                    if hl["page"] == note["page"]:
                        matched = hl
                        break
            if matched is not None:
                matched["note"] = (
                    f"{matched['note']}\n{note['text']}" if matched["note"] else note["text"]
                )
            else:
                orphan_notes.append(note)

        final_highlights: list[Highlight] = []
        seen_texts: set[str] = set()
        for hl in bucket["highlights"]:
            if exclude_max_words > 0 and _word_count(hl["text"]) <= exclude_max_words and not hl["note"]:
                continue
            dedup_key = hl["text"].lower()
            if dedup_key in seen_texts:
                continue
            seen_texts.add(dedup_key)
            final_highlights.append(
                Highlight(
                    text=hl["text"],
                    note=hl["note"],
                    chapter="Highlights",
                    page=hl["page"],
                    datetime=hl["datetime"],
                )
            )

        for note in orphan_notes:
            final_highlights.append(
                Highlight(
                    text=note["text"],
                    note=None,
                    chapter="Notes",
                    page=note["page"],
                    datetime=note["datetime"],
                )
            )

        if final_highlights:
            books.append(
                BookHighlights(
                    book_id=bucket["title"].lower().replace(" ", "-"),
                    title=bucket["title"],
                    author=bucket["author"],
                    language=None,
                    status="complete",
                    started_at=earliest_highlight_date(final_highlights),
                    finished_at=latest_highlight_date(final_highlights),
                    updated_at=today_dmy,
                    highlights=final_highlights,
                )
            )

    return books

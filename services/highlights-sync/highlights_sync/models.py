from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

_ILLEGAL_FILENAME_CHARS = re.compile(r'[\\/:*?"<>|\x00-\x1f]')
_WHITESPACE_RE = re.compile(r"\s+")


@dataclass(frozen=True)
class Highlight:
    text: str
    note: str | None = None
    chapter: str | None = None
    page: int | str | None = None
    datetime: str | None = None
    color: str | None = None
    drawer: str | None = None


@dataclass(frozen=True)
class BookHighlights:
    book_id: str
    title: str
    author: str | None = None
    year: int | None = None
    language: str | None = None
    category: str | None = None
    keywords: str | None = None
    pages: int | None = None
    status: str | None = None
    started_at: str | None = None
    finished_at: str | None = None
    reading_time: str | None = None
    updated_at: str | None = None
    highlights: list[Highlight] = field(default_factory=list)


def parse_year(raw: Any) -> int | None:
    """Extract a 4-digit publication year from an int or date string."""
    if raw is None or isinstance(raw, bool):
        return None
    if isinstance(raw, int):
        return raw if 1000 <= raw <= 2100 else None
    match = re.search(r"\b(1\d{3}|20\d{2}|2100)\b", str(raw))
    return int(match.group(1)) if match else None


def parse_positive_int(raw: Any) -> int | None:
    if raw is None or isinstance(raw, bool):
        return None
    try:
        val = int(raw)
        return val if val > 0 else None
    except (TypeError, ValueError):
        return None


def format_reading_time(raw: Any) -> str | None:
    """Format reading time in seconds (e.g. 22800 -> '6h 20m') or pass through a formatted string."""
    if raw is None or isinstance(raw, bool):
        return None
    if isinstance(raw, str):
        cleaned = raw.strip()
        if not cleaned:
            return None
        try:
            seconds = float(cleaned)
        except ValueError:
            return cleaned
    elif isinstance(raw, (int, float)):
        seconds = float(raw)
    else:
        return None

    if seconds <= 0:
        return None
    total_mins = max(1, round(seconds / 60))
    hours, mins = divmod(total_mins, 60)
    if hours and mins:
        return f"{hours}h {mins}m"
    if hours:
        return f"{hours}h"
    return f"{mins}m"


def _clean_str(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text if text else None


def normalize_language_tag(value: str | None) -> str | None:
    cleaned = _clean_str(value)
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


def _parse_datetime(raw: str | int | float | None) -> datetime | None:
    if raw is None:
        return None
    if isinstance(raw, (int, float)):
        return datetime.fromtimestamp(raw, tz=timezone.utc).replace(tzinfo=None)

    text = str(raw).strip()
    if not text:
        return None

    for fmt in (
        "%Y-%m-%d %H:%M:%S",
        "%Y-%m-%dT%H:%M:%SZ",
        "%Y-%m-%dT%H:%M:%S%z",
        "%Y-%m-%d",
        "%d/%m/%Y",
    ):
        try:
            dt = datetime.strptime(text, fmt)
            return dt.replace(tzinfo=None)
        except ValueError:
            continue

    try:
        dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
        return dt.replace(tzinfo=None)
    except ValueError:
        return None


def format_date_dmy(raw: str | int | float | None) -> str | None:
    """Format a KOReader timestamp or ISO date as DD/MM/YYYY (e.g. 25/12/2000)."""
    if raw is None:
        return None
    if isinstance(raw, (int, float)):
        return datetime.fromtimestamp(raw, tz=timezone.utc).strftime("%d/%m/%Y")

    text = str(raw).strip()
    if not text:
        return None

    # Already DD/MM/YYYY
    if re.fullmatch(r"\d{2}/\d{2}/\d{4}", text):
        return text

    dt = _parse_datetime(text)
    if dt is not None:
        return dt.strftime("%d/%m/%Y")
    return text


def earliest_highlight_date(highlights: list[Highlight]) -> str | None:
    """Return the earliest highlight date formatted as DD/MM/YYYY, if any."""
    earliest: datetime | None = None
    for hl in highlights:
        dt = _parse_datetime(hl.datetime)
        if dt is not None and (earliest is None or dt < earliest):
            earliest = dt
    return earliest.strftime("%d/%m/%Y") if earliest is not None else None


def latest_highlight_date(highlights: list[Highlight]) -> str | None:
    """Return the latest highlight date formatted as DD/MM/YYYY, if any."""
    latest: datetime | None = None
    for hl in highlights:
        dt = _parse_datetime(hl.datetime)
        if dt is not None and (latest is None or dt > latest):
            latest = dt
    return latest.strftime("%d/%m/%Y") if latest is not None else None


def sanitize_filename(name: str | None, fallback: str = "Untitled", max_length: int = 120) -> str:
    cleaned = _clean_str(name) or fallback
    cleaned = _ILLEGAL_FILENAME_CHARS.sub(" ", cleaned)
    cleaned = _WHITESPACE_RE.sub(" ", cleaned).strip(" .")
    if not cleaned:
        return fallback
    if len(cleaned) > max_length:
        cleaned = cleaned[:max_length].rstrip(" .")
    return cleaned or fallback


def parse_book_json(path: Path) -> BookHighlights:
    raw = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise ValueError(f"Expected JSON object in {path}")

    title = _clean_str(raw.get("title")) or path.stem
    book_id = _clean_str(raw.get("book_id")) or path.stem
    author = _clean_str(raw.get("author") or raw.get("authors"))
    year = parse_year(raw.get("year") or raw.get("published") or raw.get("date"))
    language = normalize_language_tag(raw.get("language"))
    category = _clean_str(raw.get("category"))
    keywords = _clean_str(raw.get("keywords"))
    pages = parse_positive_int(raw.get("pages"))
    status = _clean_str(raw.get("status"))
    reading_time = format_reading_time(
        raw.get("reading_time") if raw.get("reading_time") is not None else raw.get("reading_time_seconds")
    )
    updated_at = format_date_dmy(raw.get("updated_at")) or datetime.now(tz=timezone.utc).strftime("%d/%m/%Y")

    highlights: list[Highlight] = []
    for item in raw.get("highlights") or []:
        if not isinstance(item, dict):
            continue
        text = _clean_str(item.get("text"))
        if not text:
            continue
        page_raw = item.get("page")
        if page_raw is None:
            page_raw = item.get("pageno")
        highlights.append(
            Highlight(
                text=text,
                note=_clean_str(item.get("note")),
                chapter=_clean_str(item.get("chapter")),
                page=page_raw,
                datetime=_clean_str(item.get("datetime")),
                color=_clean_str(item.get("color")),
                drawer=_clean_str(item.get("drawer")),
            )
        )

    started_at = format_date_dmy(raw.get("started_at")) or earliest_highlight_date(highlights)
    finished_at = format_date_dmy(raw.get("finished_at"))

    return BookHighlights(
        book_id=book_id,
        title=title,
        author=author,
        year=year,
        language=language,
        category=category,
        keywords=keywords,
        pages=pages,
        status=status,
        started_at=started_at,
        finished_at=finished_at,
        reading_time=reading_time,
        updated_at=updated_at,
        highlights=highlights,
    )

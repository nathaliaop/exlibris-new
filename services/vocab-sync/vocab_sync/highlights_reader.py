from __future__ import annotations

import json
import logging
import re
from datetime import datetime, timezone
from pathlib import Path

from .models import VocabEntry, normalize_language_tag

logger = logging.getLogger(__name__)

_WORD_RE = re.compile(r"\S+")


def word_count(text: str) -> int:
    return len(_WORD_RE.findall(text.strip()))


def _parse_datetime_to_unix(raw: str | None) -> int:
    if not raw:
        return 0
    text = raw.strip()
    for fmt in (
        "%Y-%m-%d %H:%M:%S",
        "%Y-%m-%dT%H:%M:%SZ",
        "%Y-%m-%dT%H:%M:%S%z",
        "%Y-%m-%d",
    ):
        try:
            dt = datetime.strptime(text, fmt)
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            return int(dt.timestamp())
        except ValueError:
            continue
    try:
        dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return int(dt.timestamp())
    except ValueError:
        return 0


def highlights_dir_fingerprint(highlights_dir: Path) -> str:
    if not highlights_dir.exists():
        return ""
    parts: list[str] = []
    for path in sorted(highlights_dir.glob("*.json")):
        try:
            st = path.stat()
            parts.append(f"{path.name}:{st.st_size}:{st.st_mtime_ns}")
        except OSError:
            continue
    return "|".join(parts)


def read_nook_highlights(
    highlights_dir: Path,
    drawer: str = "underscore",
) -> list[VocabEntry]:
    """Read Nook vocabulary annotations from KOReader highlight JSON files.

    Deterministically selects annotations whose `drawer` matches `drawer`
    (default `"underscore"`, set by `patches/2-nook-highlight-menu.lua`),
    regardless of word count, while excluding `"lighten"` quote highlights.
    """
    if not highlights_dir.exists() or not drawer:
        return []

    target_drawer = drawer.strip().lower()
    entries: list[VocabEntry] = []
    for path in sorted(highlights_dir.glob("*.json")):
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except Exception as exc:
            logger.warning("Skipping unreadable highlights JSON %s: %s", path.name, exc)
            continue
        if not isinstance(raw, dict):
            continue

        book_title = (raw.get("title") or "").strip() or None
        book_lang = normalize_language_tag(raw.get("language"))
        fallback_ts = _parse_datetime_to_unix(raw.get("updated_at"))

        for item in raw.get("highlights") or []:
            if not isinstance(item, dict):
                continue
            item_drawer = (item.get("drawer") or "").strip().lower()
            if item_drawer != target_drawer:
                continue
            text = (item.get("text") or "").strip()
            if not text:
                continue

            ts = _parse_datetime_to_unix(item.get("datetime")) or fallback_ts
            entries.append(
                VocabEntry(
                    word=text,
                    create_time=ts,
                    prev_context=item.get("prev_context"),
                    next_context=item.get("next_context"),
                    highlight=text if (item.get("prev_context") or item.get("next_context")) else None,
                    book=book_title,
                    language=book_lang,
                )
            )
    return entries

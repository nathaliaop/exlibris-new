"""Keeps the Obsidian notes a copy of the quotes in shelf, which is where they are written, corrected and removed.

A note is shelf's from the first time it is written here, and says so in its properties (`shelf_id`). From then on only
this module touches its quotes, all of them in one block; anything else you wrote in the note stays as it is. The first
time, and whenever many quotes would go at once, a copy of the note is kept in `.exlibris/` next to the notes' folder.
"""

from __future__ import annotations

import json
import logging
import time
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from .models import Highlight, sanitize_filename
from .renderer import (
    HIGHLIGHTS_END,
    HIGHLIGHTS_START,
    count_quotes,
    cut_block,
    drop_old_quotes,
    extract_frontmatter_str,
    has_words,
    render_from_shelf,
    render_rabbit_hole_from_shelf,
)
from .syncer import RABBIT_HOLE_FILE, atomic_write_text

logger = logging.getLogger(__name__)

# shelf's database sleeps between questions. Asking more often would keep it awake, and it is free only so many hours.
EVERY_SECONDS = 1800
MANY_QUOTES = 10
MANY_BOOKS = 3


@dataclass(frozen=True)
class ShelfBook:
    id: str
    reader_id: str | None
    title: str
    author: str | None
    from_notes: bool
    quotes: list[Highlight] = field(default_factory=list)
    lookups: list[tuple[Highlight, bool]] = field(default_factory=list)


def _parse_book(raw: dict[str, Any]) -> ShelfBook:
    quotes: list[Highlight] = []
    lookups: list[tuple[Highlight, bool]] = []
    for h in raw["highlights"]:
        hl = Highlight(text=str(h["text"]), note=h.get("note") or None, chapter=h.get("chapter") or None, page=h.get("page"), datetime=h.get("datetime"))
        if h["kind"] == "lookup":
            lookups.append((hl, bool(h["done"])))
        else:
            quotes.append(hl)
    return ShelfBook(str(raw["id"]), raw.get("reader_id") or None, str(raw["title"]), raw.get("author") or None, bool(raw["from_notes"]), quotes, lookups)


class ShelfNotes:
    def __init__(
        self,
        output_root: Path,
        api_url: str,
        token: str,
        note_of_reader_book: Callable[[str], Path | None] = lambda _book_id: None,
        timeout: float = 60.0,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.output_root = output_root
        self.copies = output_root.parent / ".exlibris"
        self._url = api_url.rstrip("/") + "/reader"
        self._token = token
        self._note_of_reader_book = note_of_reader_book
        self._timeout = timeout
        self._clock = clock
        self._not_before = float("-inf")
        self._seen = ""

    def ask_soon(self) -> None:
        """The e-reader just told shelf something, so there is probably news."""
        self._not_before = float("-inf")

    def sync(self) -> int:
        """Bring the notes up to date, every half hour at most. Returns how many changed. Never raises."""
        if self._clock() < self._not_before:
            return 0
        self._not_before = self._clock() + EVERY_SECONDS
        try:
            stamp, books = self._ask_all()
            if books is None:
                return 0
            changed = self._write(books)
        except (OSError, ValueError, KeyError, TypeError) as exc:
            # Nothing is taken out of a note because shelf was away.
            logger.warning("No quotes from shelf this time: %s", exc)
            return 0
        self._seen = stamp
        if changed:
            logger.info("Brought %d note(s) up to date with shelf", changed)
        return changed

    def _ask_all(self) -> tuple[str, list[ShelfBook] | None]:
        """Every book, and the name of this answer. None when it is the one already written down."""
        answer = self._ask({"seen": self._seen} if self._seen else {})
        stamp = str(answer["stamp"])
        if answer.get("same"):
            return stamp, None
        books = [_parse_book(b) for b in answer["books"]]
        while answer["next"]:
            answer = self._ask({"after": str(answer["next"])})
            books += [_parse_book(b) for b in answer["books"]]
        return stamp, books

    def _ask(self, params: dict[str, str]) -> dict[str, Any]:
        url = self._url + ("?" + urllib.parse.urlencode(params) if params else "")
        request = urllib.request.Request(url, headers={"Authorization": f"Bearer {self._token}", "User-Agent": "Exlibris/1.0"})
        with urllib.request.urlopen(request, timeout=self._timeout) as response:
            answer = json.loads(response.read().decode("utf-8"))
        if not isinstance(answer, dict):
            raise ValueError("expected a JSON object")
        return answer

    def _write(self, books: list[ShelfBook]) -> int:
        notes = self._read_notes()
        owned = {sid: path for path, text in notes.items() if (sid := extract_frontmatter_str(text, "shelf_id")) and path.name != RABBIT_HOLE_FILE}
        by_title = {t.casefold(): path for path, text in notes.items() if (t := extract_frontmatter_str(text, "title")) and path.name != RABBIT_HOLE_FILE}
        # Two copies of a book can share a note.
        targets: dict[Path, list[ShelfBook]] = {}
        twins: dict[Path, Path] = {}
        for book in books:
            if not book.quotes:
                continue
            named = self.output_root / f"{sanitize_filename(book.title)}.md"
            raw = self._note_of_reader_book(book.reader_id) if book.reader_id else None
            path = owned.get(book.id) or (named if named in notes else None) or by_title.get(book.title.casefold()) or (raw if raw in notes else None) or named
            targets.setdefault(path, []).append(book)
            if raw is not None and raw != path and raw in notes and raw not in owned.values():
                twins[raw] = path

        changed = 0
        for path, group in targets.items():
            existing = notes.get(path)
            changed += self._write_note(path, existing, group)
        for path in twins:
            # What KOReader wrote before shelf had the book under another title.
            if path not in targets:
                changed += self._clear(path, notes[path])

        gone = [path for path in owned.values() if path not in targets]
        if len(gone) > MANY_BOOKS:
            logger.warning("shelf no longer has the quotes of %d books at once. Their notes are left as they were", len(gone))
        else:
            for path in gone:
                changed += self._clear(path, notes[path])
        return changed + self._write_rabbit_hole(books, notes)

    def _read_notes(self) -> dict[Path, str]:
        if not self.output_root.exists():
            return {}
        return {path: path.read_text(encoding="utf-8") for path in sorted(self.output_root.glob("*.md"))}

    def _write_note(self, path: Path, existing: str | None, group: list[ShelfBook]) -> int:
        quotes = [hl for book in group for hl in book.quotes]
        first = group[0]
        body = existing
        if existing is not None and extract_frontmatter_str(existing, "shelf_id") is None:
            body = drop_old_quotes(existing, quotes, everything=any(b.from_notes for b in group))
        content = render_from_shelf(first.title, first.author, first.id, first.reader_id, quotes, body)
        if content == existing:
            return 0
        if existing is not None:
            before = count_quotes(existing)
            if extract_frontmatter_str(existing, "shelf_id") is None:
                self._keep_copy(path, existing, "first")
            elif before - len(quotes) >= MANY_QUOTES and len(quotes) * 2 < before:
                self._keep_copy(path, existing, time.strftime("%Y-%m-%d-%H%M%S"))
        return int(atomic_write_text(path, content))

    def _clear(self, path: Path, existing: str) -> int:
        """Takes the quotes out, and the whole note when nothing of yours is in it."""
        self._keep_copy(path, existing, time.strftime("%Y-%m-%d-%H%M%S"))
        around = cut_block(existing, HIGHLIGHTS_START, HIGHLIGHTS_END)
        left = existing if around is None else "\n\n".join(p for p in (around[0].rstrip(), around[1].strip()) if p) + "\n"
        if not has_words(left):
            path.unlink()
            return 1
        return int(atomic_write_text(path, left))

    def _keep_copy(self, path: Path, text: str, when: str) -> None:
        folder = self.copies / when
        copy = folder / path.name
        if not copy.exists():
            atomic_write_text(copy, text)

    def _write_rabbit_hole(self, books: list[ShelfBook], notes: dict[Path, str]) -> int:
        path = self.output_root / RABBIT_HOLE_FILE
        existing = notes.get(path)
        items = sorted(((b.title, b.lookups) for b in books if b.lookups), key=lambda b: b[0].casefold())
        if not items and existing is None:
            return 0
        content = render_rabbit_hole_from_shelf(items, existing)
        if content == existing:
            return 0
        if existing is not None and extract_frontmatter_str(existing, "shelf_id") is None:
            self._keep_copy(path, existing, "first")
        return int(atomic_write_text(path, content))

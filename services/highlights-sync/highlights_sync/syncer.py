from __future__ import annotations

import json
import logging
import os
import urllib.parse
import urllib.request
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Callable

from .models import BookHighlights, Highlight, parse_book_json, parse_year, sanitize_filename
from .renderer import (
    HIGHLIGHTS_END,
    HIGHLIGHTS_START,
    checked_items,
    extract_frontmatter_str,
    extract_frontmatter_year,
    has_user_content_outside_markers,
    render_book_markdown,
    render_rabbit_hole_markdown,
    set_properties,
)

logger = logging.getLogger(__name__)

RABBIT_HOLE_FILE = "_rabbit_hole.md"
NOOK_DRAWER = "underscore"
RABBIT_HOLE_DRAWER = "invert"

_TECHNICAL_KEYWORDS = (
    "computer science",
    "programming",
    "compilers",
    "software engineering",
    "software development",
    "algorithms",
    "artificial intelligence",
    "machine learning",
    "databases",
    "data structures",
    "distributed systems",
    "operating systems",
    "computer engineering",
    "web development",
    "ciência da computação",
    "programação",
    "inteligência artificial",
)

_NARRATIVE_NONFICTION_KEYWORDS = (
    "biography",
    "autobiography",
    "memoir",
    "memoirs",
    "true crime",
    "serial killers",
    "serial murders",
    "criminal investigation",
    "personal narratives",
    "biografia",
    "autobiografia",
    "memórias",
)

_FICTION_KEYWORDS = (
    "fiction",
    "novel",
    "novels",
    "short stories",
    "science fiction",
    "fantasy",
    "thriller",
    "horror",
    "mystery",
    "detective",
    "drama",
    "plays",
    "poetry",
    "romance",
    "dystopian",
    "ficção",
    "romance policial",
    "contos",
    "literatura",
)


def classify_category(subjects: list[str]) -> str | None:
    """Classify a book into fiction / non-fiction / informational / technical from subject tags."""
    cleaned = [s.strip().lower() for s in subjects if s and s.strip()]
    if not cleaned:
        return None
    blob = " | ".join(cleaned)
    if any(kw in blob for kw in _TECHNICAL_KEYWORDS):
        return "technical"
    if any(kw in blob for kw in _NARRATIVE_NONFICTION_KEYWORDS):
        return "non-fiction"
    if any(kw in blob for kw in _FICTION_KEYWORDS):
        return "fiction"
    return "informational"


def lookup_openlibrary_metadata(
    title: str,
    author: str | None = None,
    timeout: float = 5.0,
) -> tuple[int | None, list[str]]:
    """Look up a book's first publication year and subjects via Open Library Search API."""
    params: dict[str, str] = {"title": title, "fields": "first_publish_year,subject", "limit": "1"}
    if author:
        params["author"] = author
    url = "https://openlibrary.org/search.json?" + urllib.parse.urlencode(params)
    req = urllib.request.Request(url, headers={"User-Agent": "Exlibris/1.0"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        docs = data.get("docs") or []
        if docs and isinstance(docs[0], dict):
            year = parse_year(docs[0].get("first_publish_year"))
            raw_subjects = docs[0].get("subject") or []
            subjects = [str(s) for s in raw_subjects if isinstance(s, str)][:25]
            return year, subjects
    except Exception as exc:
        logger.debug("Open Library metadata lookup failed for %r: %s", title, exc)
    return None, []


@dataclass(frozen=True)
class SyncResult:
    books_processed: int = 0
    files_written: int = 0
    files_removed: int = 0


def atomic_write_text(path: Path, content: str) -> bool:
    """Write file atomically only if content changed. Returns True if written."""
    if path.exists():
        try:
            if path.read_text(encoding="utf-8") == content:
                return False
        except OSError:
            pass
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.with_name(f".{path.name}.tmp")
    tmp_path.write_text(content, encoding="utf-8")
    os.replace(tmp_path, path)
    return True


def _split_highlights_by_drawer(
    highlights: list[Highlight],
) -> tuple[list[Highlight], list[Highlight]]:
    """Split highlights into (quotes_for_book_note, rabbit_hole_items).

    - `drawer == "underscore"` (Nook vocabulary) is excluded from Obsidian.
    - `drawer == "invert"` goes to central `Rabbit Hole.md`.
    - All other highlights (`lighten`, `strikeout`, or `None` from My Clippings)
      go to the book's Markdown note.
    """
    quotes: list[Highlight] = []
    rabbit_hole: list[Highlight] = []
    for hl in highlights:
        drawer = (hl.drawer or "").strip().lower()
        if drawer == NOOK_DRAWER:
            continue
        if drawer == RABBIT_HOLE_DRAWER:
            rabbit_hole.append(hl)
        else:
            quotes.append(hl)
    return quotes, rabbit_hole


class HighlightsSyncer:
    def __init__(
        self,
        source_dir: Path,
        vault_dir: Path,
        highlights_subdir: str = "Exlibris",
        metadata_lookup: Callable[[str, str | None], tuple[int | None, list[str]]] | None = lookup_openlibrary_metadata,
    ) -> None:
        self.source_dir = source_dir
        self.output_root = vault_dir / highlights_subdir
        self._metadata_lookup = metadata_lookup
        self._metadata_cache: dict[tuple[str, str | None], tuple[int | None, list[str]]] = {}
        self._fingerprints: dict[Path, tuple[int, int]] = {}
        self._cached_books: dict[Path, BookHighlights] = {}

    def _lookup_remote_metadata(self, book: BookHighlights) -> tuple[int | None, list[str]]:
        if self._metadata_lookup is None:
            return None, []
        key = (book.title.strip().lower(), book.author.strip().lower() if book.author else None)
        if key not in self._metadata_cache:
            self._metadata_cache[key] = self._metadata_lookup(book.title, book.author)
        return self._metadata_cache[key]

    def _enrich_metadata(self, book: BookHighlights, existing: str | None) -> BookHighlights:
        year = book.year if book.year is not None else extract_frontmatter_year(existing)
        category = extract_frontmatter_str(existing, "category") or book.category

        if category is None and book.keywords:
            kw_list = [part.strip() for part in book.keywords.replace("\n", ",").split(",") if part.strip()]
            category = classify_category(kw_list)

        if year is None or category is None:
            ol_year, ol_subjects = self._lookup_remote_metadata(book)
            if year is None:
                year = ol_year
            if category is None and ol_subjects:
                category = classify_category(ol_subjects)

        if year != book.year or category != book.category:
            return replace(book, year=year, category=category)
        return book

    def path_of(self, book: BookHighlights) -> Path:
        """The note of a book: the one shelf gave it, or the one with its name."""
        named = self.output_root / f"{sanitize_filename(book.title, fallback=book.book_id)}.md"
        for path in self.output_root.glob("*.md") if self.output_root.exists() else ():
            if path != named and extract_frontmatter_str(path.read_text(encoding="utf-8"), "book_id") == book.book_id:
                return path
        return named

    def note_of(self, book_id: str) -> Path | None:
        """Where KOReader's own words about a book are, by its id there."""
        for book in self._cached_books.values():
            if book.book_id == book_id:
                return self.output_root / f"{sanitize_filename(book.title, fallback=book.book_id)}.md"
        return None

    def ticked(self) -> set[str]:
        """What was already ticked in the rabbit hole."""
        path = self.output_root / RABBIT_HOLE_FILE
        return checked_items(path.read_text(encoding="utf-8")) if path.exists() else set()

    def describe(self, book: BookHighlights) -> BookHighlights:
        """The book with its year and category filled in, from its note when there is one."""
        book_path = self.path_of(book)
        existing = book_path.read_text(encoding="utf-8") if book_path.exists() else None
        return self._enrich_metadata(book, existing)

    def sync_all(self, force: bool = False) -> SyncResult:
        if not self.source_dir.exists():
            logger.debug("Highlights source dir does not exist yet: %s", self.source_dir)
            return SyncResult()

        books_processed = 0
        files_written = 0
        files_removed = 0
        any_changed = False

        current_paths = sorted(self.source_dir.glob("*.json"))
        current_set = set(current_paths)
        for stale in list(self._fingerprints.keys()):
            if stale not in current_set:
                self._fingerprints.pop(stale, None)
                self._cached_books.pop(stale, None)
                any_changed = True

        for json_path in current_paths:
            try:
                st = json_path.stat()
            except OSError:
                continue
            fp = (st.st_size, st.st_mtime_ns)
            if not force and self._fingerprints.get(json_path) == fp:
                continue

            try:
                book = parse_book_json(json_path)
            except Exception as exc:
                logger.warning("Skipping invalid highlights JSON %s: %s", json_path.name, exc)
                continue

            written, removed = self.sync_book(book)
            self._fingerprints[json_path] = fp
            self._cached_books[json_path] = book
            books_processed += 1
            files_written += written
            files_removed += removed
            any_changed = True

        if any_changed:
            if self._sync_rabbit_hole():
                files_written += 1

        if books_processed or any_changed:
            logger.info(
                "Synced %d book(s): written=%d removed=%d",
                books_processed,
                files_written,
                files_removed,
            )
        return SyncResult(
            books_processed=books_processed,
            files_written=files_written,
            files_removed=files_removed,
        )

    def sync_book(self, book: BookHighlights, managed: bool = True) -> tuple[int, int]:
        """Write or remove a single book's <Exlibris>/<Book Title>.md note."""
        self.output_root.mkdir(parents=True, exist_ok=True)
        book_path = self.path_of(book)
        existing = book_path.read_text(encoding="utf-8") if book_path.exists() else None
        shelf_id = extract_frontmatter_str(existing, "shelf_id")
        if existing is not None and shelf_id is not None:
            # Its quotes and its title are shelf's. Where you are in it still comes from here.
            return int(atomic_write_text(book_path, self._with_progress(book, existing))), 0

        quotes, _rabbit_hole = _split_highlights_by_drawer(book.highlights)
        if not quotes:
            if book_path.exists():
                try:
                    existing_text = book_path.read_text(encoding="utf-8")
                except OSError:
                    existing_text = ""
                if (
                    HIGHLIGHTS_START in existing_text
                    and HIGHLIGHTS_END in existing_text
                    and not has_user_content_outside_markers(existing_text)
                ):
                    book_path.unlink()
                    return 0, 1
            return 0, 0

        book = self._enrich_metadata(book, existing)
        content = render_book_markdown(book, quotes, existing_content=existing, managed=managed)
        written = 1 if atomic_write_text(book_path, content) else 0
        return written, 0

    def _with_progress(self, book: BookHighlights, existing: str) -> str:
        book = self._enrich_metadata(book, existing)
        return set_properties(
            existing,
            {
                "year": str(book.year) if book.year else None,
                "category": book.category,
                "language": book.language,
                "pages": str(book.pages) if book.pages else None,
                "status": book.status,
                "started_at": book.started_at,
                "finished_at": book.finished_at,
                "reading_time": book.reading_time,
                "updated_at": book.updated_at,
            },
        )

    def _sync_rabbit_hole(self) -> bool:
        books_items: list[tuple[str, list[Highlight]]] = []
        for book in sorted(self._cached_books.values(), key=lambda b: b.title.lower()):
            _, rh_items = _split_highlights_by_drawer(book.highlights)
            if rh_items:
                book_stem = sanitize_filename(book.title, fallback=book.book_id)
                books_items.append((book_stem, rh_items))

        if not books_items:
            return False

        rh_path = self.output_root / RABBIT_HOLE_FILE
        existing = rh_path.read_text(encoding="utf-8") if rh_path.exists() else None
        if extract_frontmatter_str(existing, "shelf_id") is not None:
            return False
        content = render_rabbit_hole_markdown(books_items, existing_content=existing)
        return atomic_write_text(rh_path, content)

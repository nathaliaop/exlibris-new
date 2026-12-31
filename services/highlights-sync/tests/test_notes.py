from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import pytest

from highlights_sync.models import BookHighlights, Highlight
from highlights_sync.notes import EVERY_SECONDS, ShelfNotes
from highlights_sync.syncer import HighlightsSyncer


@pytest.fixture
def shelf(monkeypatch: pytest.MonkeyPatch):
    """Answers as shelf does, two books at a time."""
    monkeypatch.setenv("no_proxy", "127.0.0.1")
    state: dict = {"books": [], "status": 200, "stamp": "1", "asked": []}

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            asked = {k: v[0] for k, v in parse_qs(urlparse(self.path).query).items()}
            state["asked"].append(asked)
            assert self.headers["Authorization"] == "Bearer secret"
            if asked.get("seen") == state["stamp"]:
                answer: dict = {"stamp": state["stamp"], "same": True}
            else:
                left = [b for b in state["books"] if b.get("id", "") > asked.get("after", "")]
                answer = {"stamp": state["stamp"], "books": left[:2], "next": left[1]["id"] if len(left) > 2 else None}
            self.send_response(state["status"])
            self.end_headers()
            self.wfile.write(json.dumps(answer).encode())

        def log_message(self, *_args: object) -> None:
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    state["url"] = f"http://127.0.0.1:{server.server_port}/api"
    yield state
    server.shutdown()
    server.server_close()


def quote(text: str, **more: object) -> dict:
    return {"text": text, "note": "", "chapter": "", "page": None, "datetime": "2026-12-01", "kind": "quote", "done": False, **more}


def book(id: str, title: str, *quotes: dict, **more: object) -> dict:
    return {"id": id, "reader_id": None, "title": title, "author": "Octavia E. Butler", "from_notes": False, "highlights": list(quotes), **more}


class Home:
    def __init__(self, tmp_path: Path, shelf: dict) -> None:
        self.shelf = shelf
        self.now = 0.0
        self.syncer = HighlightsSyncer(tmp_path / "src", tmp_path / "vault", metadata_lookup=None)
        self.root = self.syncer.output_root
        self.root.mkdir(parents=True)
        self.notes = ShelfNotes(self.root, shelf["url"], "secret", self.syncer.note_of, clock=lambda: self.now)

    def says(self, *books: dict) -> int:
        self.shelf["books"] = list(books)
        self.shelf["stamp"] += "+"
        self.now += EVERY_SECONDS
        return self.notes.sync()

    def text(self, name: str) -> str:
        return (self.root / f"{name}.md").read_text(encoding="utf-8")

    def copies(self) -> list[str]:
        return sorted(p.name for p in self.notes.copies.rglob("*.md"))


@pytest.fixture
def home(tmp_path: Path, shelf: dict) -> Home:
    return Home(tmp_path, shelf)


OLD = """---
title: Kindred
author: Octavia E. Butler
year: 1979
mine: keep
tags:
  - books
---

My thoughts first.

## The Fire

*01/02/2024 · p. 7*
> Old words
> on two lines

**Note:** a note

---

*01/02/2024 · p. 9*
> Mispelt

## Epilogue

> [!tip] A box of mine

*02/02/2024*
> Not in shelf

My thoughts last.
"""


def test_a_new_note_follows_shelf(home: Home) -> None:
    assert home.says(book("1", "Kindred", quote("Typed by me", page="1:05", chapter="The Fire", note="why"))) == 1
    note = home.text("Kindred")
    assert "## The Fire\n\n*01/12/2026 · 1:05*\n> Typed by me\n\n**Note:** why" in note
    assert "From shelf" not in note
    assert home.says(book("1", "Kindred", quote("Corrected"))) == 1
    assert "Typed by me" not in home.text("Kindred") and "> Corrected" in home.text("Kindred")
    assert home.says(book("1", "Kindred", quote("Corrected"))) == 0
    assert home.says() == 1
    assert not (home.root / "Kindred.md").exists() and home.copies() == ["Kindred.md"]


def test_asks_rarely_and_hears_nothing_twice(home: Home) -> None:
    home.says(book("1", "Kindred", quote("a")))
    calls = len(home.shelf["asked"])
    assert home.notes.sync() == 0 and len(home.shelf["asked"]) == calls
    home.notes.ask_soon()
    assert home.notes.sync() == 0
    assert home.shelf["asked"][-1] == {"seen": home.shelf["stamp"]}


def test_books_come_in_parts(home: Home) -> None:
    assert home.says(*[book(str(i), f"Book {i}", quote("a")) for i in range(5)]) == 5


def test_an_old_note_loses_only_what_shelf_has(home: Home) -> None:
    (home.root / "Kindred.md").write_text(OLD, encoding="utf-8")
    home.says(book("1", "Kindred", quote("Old words\non two lines", chapter="The Fire"), quote("Misspelt")))
    note = home.text("Kindred")
    assert note.count("Old words") == 1 and "a note" not in note
    for kept in ("mine: keep", "year: 1979", "My thoughts first.", "> [!tip] A box of mine", "> Not in shelf", "My thoughts last.", "> Mispelt"):
        assert kept in note
    assert (home.notes.copies / "first" / "Kindred.md").read_text(encoding="utf-8") == OLD


def test_an_old_note_shelf_read_is_all_shelfs(home: Home) -> None:
    (home.root / "Kindred.md").write_text(OLD, encoding="utf-8")
    home.says(book("1", "Kindred", quote("Misspelt"), from_notes=True))
    note = home.text("Kindred")
    assert not any(gone in note for gone in ("Old words", "Mispelt", "Not in shelf", "## The Fire"))
    assert all(kept in note for kept in ("My thoughts first.", "> [!tip] A box of mine", "My thoughts last.", "> Misspelt"))


def test_a_title_changed_in_shelf_keeps_its_file(home: Home) -> None:
    home.says(book("1", "2001", quote("a")))
    home.says(book("1", "2001: Uma Odisseia", quote("a")))
    assert [p.name for p in home.root.glob("*.md")] == ["2001.md"]
    assert 'title: "2001: Uma Odisseia"' in home.text("2001")


def test_koreader_does_not_undo_a_correction(home: Home) -> None:
    raw = BookHighlights(book_id="k", title="Kindred: A Novel", status="reading", highlights=[Highlight(text="Theirs", chapter="One")])
    home.syncer.sync_book(raw)
    home.syncer._cached_books[Path("k.json")] = raw
    home.says(book("1", "Kindred", quote("Mine"), reader_id="k"))
    assert [p.name for p in home.root.glob("*.md")] == ["Kindred A Novel.md"]
    home.syncer.sync_book(BookHighlights(book_id="k", title="Kindred: A Novel", status="complete", pages=287, highlights=[Highlight(text="Theirs"), Highlight(text="Newer")]))
    note = home.text("Kindred A Novel")
    assert "> Mine" in note and "Theirs" not in note
    assert 'title: "Kindred"' in note and 'status: "complete"' in note and "pages: 287" in note


def test_the_note_koreader_made_apart_goes_into_the_old_one(home: Home) -> None:
    (home.root / "Kindred.md").write_text(OLD, encoding="utf-8")
    raw = BookHighlights(book_id="k", title="Kindred: A Novel", highlights=[Highlight(text="Theirs")])
    home.syncer.sync_book(raw)
    home.syncer._cached_books[Path("k.json")] = raw
    home.says(book("1", "Kindred", quote("Theirs"), reader_id="k", from_notes=True))
    assert [p.name for p in home.root.glob("*.md")] == ["Kindred.md"]
    home.syncer.sync_book(raw)
    assert [p.name for p in home.root.glob("*.md")] == ["Kindred.md"]


def test_nothing_goes_when_shelf_is_away_odd_or_emptied(home: Home) -> None:
    books = [book(str(i), f"Book {i}", quote("a")) for i in range(5)]
    home.says(*books)
    before = {p.name: p.read_text() for p in home.root.glob("*.md")}
    home.shelf["status"] = 503
    assert home.says() == 0
    home.shelf["status"] = 200
    assert home.says({"id": "1", "title": "Kindred"}) == 0
    assert home.says() == 0
    assert {p.name: p.read_text() for p in home.root.glob("*.md")} == before


def test_keeps_a_copy_when_many_quotes_go(home: Home) -> None:
    home.says(book("1", "Kindred", *[quote(f"q{i}") for i in range(20)]))
    assert home.copies() == []
    home.says(book("1", "Kindred", quote("q1")))
    assert home.copies() == ["Kindred.md"]


def test_the_rabbit_hole_is_ticked_as_in_shelf(home: Home) -> None:
    (home.root / "_rabbit_hole.md").write_text("# Rabbit Hole\n\n- [x] Old thing *(01/01/2026)*\n", encoding="utf-8")
    assert home.syncer.ticked() == {"old thing"}
    home.says(book("1", "Kindred: A Novel", quote("Slavery", kind="lookup", done=True), quote("Maryland", kind="lookup")))
    text = home.text("_rabbit_hole")
    assert "## [[Kindred A Novel|Kindred: A Novel]]" in text
    assert "- [x] Slavery" in text and "- [ ] Maryland" in text
    assert "_rabbit_hole.md" in home.copies()
    assert home.syncer._sync_rabbit_hole() is False

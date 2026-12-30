from __future__ import annotations

import json
import threading
from dataclasses import replace
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest

from highlights_sync.shelf import RETRY_FIRST_SECONDS, ShelfSender


class FakeShelf:
    """A real HTTP server that answers with whatever `status` says."""

    def __init__(self) -> None:
        self.status = 200
        self.books: list[dict] = []
        self.calls = 0
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def do_PUT(self) -> None:
                outer.calls += 1
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                if outer.status == 200:
                    assert self.path == "/api/reader"
                    assert self.headers["Authorization"] == "Bearer secret"
                    outer.books.append(body)
                self.send_response(outer.status)
                self.end_headers()

            def log_message(self, *_args: object) -> None:
                pass

        self.server = HTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.server.server_port}/api/"


@pytest.fixture
def shelf(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("no_proxy", "127.0.0.1")
    fake = FakeShelf()
    yield fake
    fake.server.shutdown()
    fake.server.server_close()


def write_book(folder: Path, name: str, **fields: object) -> Path:
    path = folder / f"{name}.json"
    path.write_text(json.dumps({"book_id": name, "title": name.title(), **fields}), encoding="utf-8")
    return path


def test_sends_a_book_whole_and_only_again_when_it_changes(tmp_path: Path, shelf: FakeShelf) -> None:
    write_book(tmp_path, "kindred", percent_finished=0.35, status="reading", highlights=[])
    sender = ShelfSender(tmp_path, shelf.url, "secret", describe=lambda b: replace(b, year=1979, category="fiction"))
    assert sender.send_changed() == 1
    assert shelf.books[0] == {
        "book_id": "kindred",
        "title": "Kindred",
        "percent_finished": 0.35,
        "status": "reading",
        "highlights": [],
        "year": 1979,
        "category": "fiction",
    }
    assert sender.send_changed() == 0
    write_book(tmp_path, "kindred", percent_finished=0.4567, status="reading", highlights=[])
    assert sender.send_changed() == 1


def test_waits_longer_each_time_shelf_is_away_and_loses_nothing(tmp_path: Path, shelf: FakeShelf) -> None:
    write_book(tmp_path, "a")
    write_book(tmp_path, "b")
    now = [0.0]
    sender = ShelfSender(tmp_path, shelf.url, "secret", clock=lambda: now[0])
    shelf.status = 503
    assert sender.send_changed() == 0
    assert shelf.calls == 1  # gives up after the first, instead of trying every book
    assert sender.send_changed() == 0
    assert shelf.calls == 1
    now[0] += RETRY_FIRST_SECONDS
    sender.send_changed()
    now[0] += RETRY_FIRST_SECONDS
    sender.send_changed()
    assert shelf.calls == 2
    now[0] += RETRY_FIRST_SECONDS
    shelf.status = 200
    assert sender.send_changed() == 2


def test_one_bad_book_does_not_stop_the_others(tmp_path: Path, shelf: FakeShelf) -> None:
    (tmp_path / "broken.json").write_text("{", encoding="utf-8")
    write_book(tmp_path, "good")

    def fail(_book: object) -> None:
        raise RuntimeError("no catalogue")

    assert ShelfSender(tmp_path, shelf.url, "secret", describe=fail).send_changed() == 1

    shelf.status = 400
    refused = ShelfSender(tmp_path, shelf.url, "secret")
    refused.send_changed()
    calls = shelf.calls
    refused.send_changed()
    assert shelf.calls == calls  # refused once is refused until the book changes


def test_never_raises_when_nobody_answers(tmp_path: Path) -> None:
    write_book(tmp_path, "a")
    assert ShelfSender(tmp_path, "http://127.0.0.1:9/api", "secret").send_changed() == 0
    assert ShelfSender(tmp_path / "missing", "http://127.0.0.1:9/api", "secret").send_changed() == 0

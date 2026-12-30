"""Sends each book, exactly as KOReader described it, to the shelf media diary.

shelf keeps the last thing it heard about a book, so sending one again changes nothing. That is why nothing is
written down here: after a restart everything is simply sent once more.
"""

from __future__ import annotations

import json
import logging
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Callable

from .models import BookHighlights, parse_book_json
from .renderer import one_line

logger = logging.getLogger(__name__)

RETRY_FIRST_SECONDS = 30
RETRY_MAX_SECONDS = 3600

Fingerprint = tuple[int, int]


class ShelfSender:
    def __init__(
        self,
        source_dir: Path,
        api_url: str,
        token: str,
        describe: Callable[[BookHighlights], BookHighlights] | None = None,
        ticked: Callable[[], set[str]] = set,
        timeout: float = 20.0,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.source_dir = source_dir
        self._url = api_url.rstrip("/") + "/reader"
        self._token = token
        self._describe = describe
        self._ticked = ticked
        self._timeout = timeout
        self._clock = clock
        self._sent: dict[Path, Fingerprint] = {}
        self._wait = 0
        self._not_before = 0.0

    def send_changed(self, should_stop: Callable[[], bool] = lambda: False) -> int:
        """Send every book that is new or different. Returns how many arrived. Never raises."""
        if self._clock() < self._not_before or not self.source_dir.exists():
            return 0
        arrived = 0
        for path in sorted(self.source_dir.glob("*.json")):
            if should_stop():
                break
            try:
                st = path.stat()
                fingerprint = (st.st_size, st.st_mtime_ns)
                if self._sent.get(path) == fingerprint:
                    continue
                body = self._read(path)
            except (OSError, ValueError) as exc:
                # Half written, or not a book. It is looked at again on the next pass.
                logger.warning("Not sending %s to shelf: %s", path.name, exc)
                continue

            try:
                self._put(body)
                arrived += 1
            except urllib.error.HTTPError as exc:
                if exc.code != 400:
                    self._back_off(f"HTTP {exc.code}" + (" (is SHELF_API_TOKEN right?)" if exc.code == 401 else ""))
                    break
                # shelf cannot read this one, and will not until it changes.
                logger.error("shelf refused %s", path.name)
            except OSError as exc:
                self._back_off(str(exc))
                break
            self._sent[path] = fingerprint
        else:
            self._wait = 0
        if arrived:
            logger.info("Sent %d book(s) to shelf", arrived)
        return arrived

    def _read(self, path: Path) -> dict[str, Any]:
        raw = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            raise ValueError("expected a JSON object")
        book = parse_book_json(path)
        if self._describe is not None:
            try:
                book = self._describe(book)
            except Exception as exc:  # a missing category must not keep the book from going
                logger.debug("No extra details for %r: %s", book.title, exc)
        done = self._ticked()
        highlights = [{**h, "done": True} if isinstance(h, dict) and one_line(str(h.get("text") or "")).lower() in done else h for h in raw.get("highlights") or []]
        return {**raw, "highlights": highlights, "book_id": book.book_id, "title": book.title, "year": book.year, "category": book.category}

    def _put(self, body: dict[str, Any]) -> None:
        request = urllib.request.Request(
            self._url,
            data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
            method="PUT",
            headers={
                "Authorization": f"Bearer {self._token}",
                "Content-Type": "application/json; charset=utf-8",
                "User-Agent": "Exlibris/1.0",
            },
        )
        with urllib.request.urlopen(request, timeout=self._timeout) as response:
            response.read()

    def _back_off(self, why: str) -> None:
        self._wait = min(RETRY_MAX_SECONDS, self._wait * 2 or RETRY_FIRST_SECONDS)
        self._not_before = self._clock() + self._wait
        logger.warning("shelf did not take the books: %s. Trying again in %ds", why, self._wait)

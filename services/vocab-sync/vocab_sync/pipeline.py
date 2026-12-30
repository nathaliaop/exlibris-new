from __future__ import annotations

import logging
import time
from dataclasses import dataclass, replace
from pathlib import Path

from .app_client import AppClient
from .diff import compute_diff
from .grimmory import GrimmoryLanguageResolver
from .highlights_reader import highlights_dir_fingerprint, read_nook_highlights
from .koreader_db import (
    DatabaseCorruptError,
    DatabaseNotReadyError,
    db_file_fingerprint,
    open_readonly_snapshot,
    read_words,
)
from .models import VocabEntry, build_card_payload, external_id_for_word
from .state import StateStore

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class SyncSummary:
    skipped: bool = False
    enqueued_upserts: int = 0
    enqueued_deletes: int = 0


@dataclass(frozen=True)
class FlushSummary:
    delivered: int = 0
    retried: int = 0
    dropped: int = 0


class VocabSyncPipeline:
    def __init__(
        self,
        vocab_db_path: Path,
        state: StateStore,
        app_client: AppClient,
        retry_interval_seconds: int = 300,
        book_languages: GrimmoryLanguageResolver | None = None,
        highlights_dir: Path | None = None,
        sync_nook_highlights: bool = False,
        nook_highlight_drawer: str = "underscore",
    ) -> None:
        self.vocab_db_path = vocab_db_path
        self.state = state
        self.app_client = app_client
        self.retry_interval_seconds = retry_interval_seconds
        self.book_languages = book_languages
        self.highlights_dir = highlights_dir
        self.sync_nook_highlights = sync_nook_highlights
        self.nook_highlight_drawer = nook_highlight_drawer
        self._last_fingerprint: str | None = None

    def _combined_fingerprint(self) -> str | None:
        db_fp = db_file_fingerprint(self.vocab_db_path)
        hl_fp = (
            highlights_dir_fingerprint(self.highlights_dir)
            if (self.sync_nook_highlights and self.highlights_dir)
            else ""
        )
        if db_fp is None and not hl_fp:
            return None
        return f"db={db_fp or 'none'}||hl={hl_fp}"

    def sync_from_db(self, force: bool = False) -> SyncSummary:
        fp = self._combined_fingerprint()
        if fp is None:
            logger.debug("Neither KOReader DB nor highlights present yet")
            return SyncSummary(skipped=True)
        if not force and fp == self._last_fingerprint:
            return SyncSummary(skipped=True)

        vocab_entries: list[VocabEntry] = []
        if self.vocab_db_path.exists() and self.vocab_db_path.stat().st_size > 0:
            try:
                with open_readonly_snapshot(self.vocab_db_path) as snap_path:
                    vocab_entries = read_words(snap_path)
            except DatabaseNotReadyError:
                pass
            except DatabaseCorruptError as exc:
                logger.error("Skipping sync because DB snapshot failed validation: %s", exc)
                return SyncSummary(skipped=True)

        # Vocabulary Builder entries take precedence if the same word is also underscored.
        merged_by_id: dict[str, VocabEntry] = {}
        if self.sync_nook_highlights and self.highlights_dir:
            for entry in read_nook_highlights(self.highlights_dir, drawer=self.nook_highlight_drawer):
                ext_id = external_id_for_word(entry.word)
                existing = merged_by_id.get(ext_id)
                if existing is None or entry.create_time >= existing.create_time:
                    merged_by_id[ext_id] = entry

        for entry in vocab_entries:
            merged_by_id[external_id_for_word(entry.word)] = entry

        entries = list(merged_by_id.values())

        if self.book_languages and self.book_languages.enabled:
            entries = [
                replace(e, language=e.language or self.book_languages.resolve(e.book))
                for e in entries
            ]

        known_cards = self.state.get_known_cards()
        diff = compute_diff(entries, known_cards)

        upserts_payloads = [
            (item.external_id, item.entry.word, item.content_hash, build_card_payload(item.entry))
            for item in diff.upserts
        ]

        if upserts_payloads or diff.deletes:
            self.state.apply_diff(upserts_payloads, diff.deletes)
            logger.info(
                "Queued %d upsert(s) and %d delete(s) from %s",
                len(upserts_payloads),
                len(diff.deletes),
                self.vocab_db_path,
            )

        self._last_fingerprint = fp
        return SyncSummary(
            skipped=False,
            enqueued_upserts=len(upserts_payloads),
            enqueued_deletes=len(diff.deletes),
        )

    def flush_outbox(self, now: float | None = None) -> FlushSummary:
        ts = time.time() if now is None else now
        items = self.state.get_due_outbox(now=ts)
        delivered = 0
        retried = 0
        dropped = 0

        for item in items:
            if item.op == "upsert" and item.payload is not None:
                res = self.app_client.upsert_card(item.external_id, item.payload)
            elif item.op == "delete":
                res = self.app_client.delete_card(item.external_id)
            else:
                logger.error("Invalid outbox item %s; dropping", item)
                self.state.complete_outbox(item.id)
                dropped += 1
                continue

            if res.ok:
                self.state.complete_outbox(item.id)
                delivered += 1
            elif res.retryable:
                attempts = item.attempts + 1
                backoff = min(self.retry_interval_seconds, 5 * (2 ** min(attempts - 1, 6)))
                self.state.reschedule_outbox(
                    item_id=item.id,
                    attempts=attempts,
                    next_attempt_at=ts + backoff,
                    last_error=res.error or "unknown error",
                )
                retried += 1
                logger.warning(
                    "Delivery failed for %s %s (attempt %d, retry in %ds): %s",
                    item.op,
                    item.external_id,
                    attempts,
                    backoff,
                    res.error,
                )
            else:
                logger.error(
                    "Permanent delivery error for %s %s; dropping: %s",
                    item.op,
                    item.external_id,
                    res.error,
                )
                self.state.complete_outbox(item.id)
                dropped += 1

        if delivered or retried or dropped:
            logger.info(
                "Outbox flush: delivered=%d retried=%d dropped=%d",
                delivered,
                retried,
                dropped,
            )
        return FlushSummary(delivered=delivered, retried=retried, dropped=dropped)

    def run_once(self, force_db: bool = False) -> tuple[SyncSummary, FlushSummary]:
        sync_summary = self.sync_from_db(force=force_db)
        flush_summary = self.flush_outbox()
        return sync_summary, flush_summary

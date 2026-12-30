from __future__ import annotations

import argparse
import csv
import json
import logging
import signal
import sys
import threading
import time
from dataclasses import replace
from pathlib import Path

from watchdog.events import FileSystemEvent, FileSystemEventHandler
from watchdog.observers import Observer

from .app_client import AppClient
from .config import Settings
from .grimmory import GrimmoryLanguageResolver
from .koreader_db import open_readonly_snapshot, read_words
from .models import build_card_payload, external_id_for_word
from .pipeline import VocabSyncPipeline
from .state import StateStore

logger = logging.getLogger("vocab_sync")


class _DbChangeHandler(FileSystemEventHandler):
    def __init__(self, target_name: str, dirty_event: threading.Event) -> None:
        self._target_names = {target_name, f"{target_name}-wal"}
        self._dirty_event = dirty_event

    def on_any_event(self, event: FileSystemEvent) -> None:
        if event.is_directory:
            return
        paths = [Path(event.src_path).name]
        dest = getattr(event, "dest_path", None)
        if dest:
            paths.append(Path(dest).name)
        if any(name in self._target_names for name in paths):
            self._dirty_event.set()


def _build_pipeline(
    settings: Settings,
) -> tuple[VocabSyncPipeline, StateStore, AppClient, GrimmoryLanguageResolver]:
    state = StateStore(settings.state_db_path)
    book_languages = GrimmoryLanguageResolver(
        state=state,
        opds_url=settings.grimmory_opds_url,
        username=settings.grimmory_opds_username,
        password=settings.grimmory_opds_password,
        miss_ttl_days=settings.grimmory_miss_ttl_days,
    )
    app_client = AppClient(
        base_url=settings.app_api_url,
        token=settings.app_api_token,
        auth_header=settings.app_auth_header,
        timeout=settings.request_timeout_seconds,
    )
    pipeline = VocabSyncPipeline(
        vocab_db_path=settings.vocab_db_path,
        state=state,
        app_client=app_client,
        retry_interval_seconds=settings.retry_interval_seconds,
        book_languages=book_languages,
        highlights_dir=settings.highlights_dir,
        sync_nook_highlights=settings.sync_nook_highlights,
        nook_highlight_drawer=settings.nook_highlight_drawer,
    )
    return pipeline, state, app_client, book_languages


def _cmd_run(settings: Settings) -> int:
    pipeline, state, app_client, book_languages = _build_pipeline(settings)
    stop_event = threading.Event()
    dirty_event = threading.Event()

    def _handle_signal(signum: int, _frame: object) -> None:
        logger.info("Received signal %d; shutting down", signum)
        stop_event.set()

    signal.signal(signal.SIGTERM, _handle_signal)
    signal.signal(signal.SIGINT, _handle_signal)

    observer: Observer | None = None
    watch_dir = settings.vocab_db_path.parent
    if watch_dir.exists():
        observer = Observer()
        observer.schedule(
            _DbChangeHandler(settings.vocab_db_path.name, dirty_event),
            str(watch_dir),
            recursive=False,
        )
        if settings.sync_nook_highlights and settings.highlights_dir.exists():
            class _JsonHandler(FileSystemEventHandler):
                def on_any_event(self, event: FileSystemEvent) -> None:
                    if not event.is_directory and Path(event.src_path).name.endswith(".json"):
                        dirty_event.set()

            observer.schedule(_JsonHandler(), str(settings.highlights_dir), recursive=False)
            logger.info("Also watching %s for Nook (%s) highlights", settings.highlights_dir, settings.nook_highlight_drawer)
        observer.start()
        logger.info("Watching %s for changes to %s", watch_dir, settings.vocab_db_path.name)
    else:
        logger.info(
            "Watch directory %s does not exist yet; polling every %ds",
            watch_dir,
            settings.poll_interval_seconds,
        )

    try:
        pipeline.run_once(force_db=True)
        last_poll = time.monotonic()

        while not stop_event.is_set():
            triggered = dirty_event.wait(timeout=settings.outbox_tick_seconds)
            if stop_event.is_set():
                break

            now_mono = time.monotonic()
            if triggered:
                dirty_event.clear()
                time.sleep(1.0)
                pipeline.sync_from_db()
                last_poll = time.monotonic()
            elif (now_mono - last_poll) >= settings.poll_interval_seconds:
                pipeline.sync_from_db()
                last_poll = now_mono

            pipeline.flush_outbox()
    finally:
        if observer is not None:
            observer.stop()
            observer.join(timeout=5)
        app_client.close()
        book_languages.close()
        state.close()

    return 0


def _cmd_once(settings: Settings) -> int:
    pipeline, state, app_client, book_languages = _build_pipeline(settings)
    try:
        sync_res, flush_res = pipeline.run_once(force_db=True)
        print(
            json.dumps(
                {
                    "sync": sync_res.__dict__,
                    "flush": flush_res.__dict__,
                },
                indent=2,
            )
        )
    finally:
        app_client.close()
        book_languages.close()
        state.close()
    return 0


def _cmd_dump(settings: Settings, fmt: str) -> int:
    state = StateStore(settings.state_db_path)
    book_languages = GrimmoryLanguageResolver(
        state=state,
        opds_url=settings.grimmory_opds_url,
        username=settings.grimmory_opds_username,
        password=settings.grimmory_opds_password,
        miss_ttl_days=settings.grimmory_miss_ttl_days,
    )
    try:
        with open_readonly_snapshot(settings.vocab_db_path) as snap:
            entries = read_words(snap)
        if book_languages.enabled:
            entries = [replace(e, language=book_languages.resolve(e.book)) for e in entries]
        cards = [build_card_payload(e) for e in entries]
        if fmt == "json":
            json.dump(cards, sys.stdout, indent=2, ensure_ascii=False)
            sys.stdout.write("\n")
        else:
            writer = csv.DictWriter(
                sys.stdout,
                fieldnames=[
                    "external_id",
                    "word",
                    "language",
                    "sentence",
                    "book",
                    "looked_up_at",
                ],
            )
            writer.writeheader()
            for card in cards:
                ctx = card["context"] or {}
                writer.writerow(
                    {
                        "external_id": card["external_id"],
                        "word": card["word"],
                        "language": card.get("language") or "",
                        "sentence": ctx.get("sentence") or "",
                        "book": card["book"] or "",
                        "looked_up_at": card["looked_up_at"],
                    }
                )
    finally:
        book_languages.close()
        state.close()
    return 0


def _cmd_status(settings: Settings) -> int:
    state = StateStore(settings.state_db_path)
    try:
        print(json.dumps(state.get_status(), indent=2))
    finally:
        state.close()
    return 0


def _cmd_import_clippings(settings: Settings, clippings_path: Path, max_words: int, dry_run: bool) -> int:
    from .clippings import parse_short_clippings
    from .models import VocabEntry

    if clippings_path.suffix.lower() == ".json":
        raw = json.loads(clippings_path.read_text(encoding="utf-8"))
        items = raw.get("items", raw) if isinstance(raw, dict) else raw
        entries = [
            VocabEntry(
                word=str(item["word"]).strip(),
                create_time=int(item.get("create_time") or 0),
                book=item.get("book"),
                language=item.get("language"),
            )
            for item in items
            if isinstance(item, dict) and str(item.get("word") or "").strip()
        ]
    else:
        entries = parse_short_clippings(clippings_path, max_words=max_words)

    if dry_run:
        preview = [
            {"word": e.word, "book": e.book, "create_time": e.create_time}
            for e in entries
        ]
        print(json.dumps({"count": len(preview), "items": preview}, indent=2, ensure_ascii=False))
        return 0

    _pipeline, state, app_client, book_languages = _build_pipeline(settings)
    sent = 0
    failed = 0
    try:
        for entry in entries:
            if book_languages.enabled:
                entry = replace(entry, language=book_languages.resolve(entry.book))
            payload = build_card_payload(entry)
            res = app_client.upsert_card(external_id_for_word(entry.word), payload)
            if res.ok:
                sent += 1
            else:
                failed += 1
                logger.error("Failed importing %r: %s", entry.word, res.error)
        print(json.dumps({"total": len(entries), "sent": sent, "failed": failed}, indent=2))
    finally:
        app_client.close()
        book_languages.close()
        state.close()
    return 0 if failed == 0 else 1


def _cmd_resync(settings: Settings) -> int:
    pipeline, state, app_client, book_languages = _build_pipeline(settings)
    try:
        cleared = state.clear_tracked_cards()
        sync_res, flush_res = pipeline.run_once(force_db=True)
        print(
            json.dumps(
                {
                    "cleared_tracked_cards": cleared,
                    "sync": sync_res.__dict__,
                    "flush": flush_res.__dict__,
                },
                indent=2,
            )
        )
    finally:
        app_client.close()
        book_languages.close()
        state.close()
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="vocab_sync", description="KOReader Vocabulary Builder sync service")
    sub = parser.add_subparsers(dest="command")
    sub.add_parser("run", help="Run continuous watcher + outbox worker (default)")
    sub.add_parser("once", help="Run a single sync + outbox flush pass")
    sub.add_parser("resync", help="Clear tracked card hashes and re-PUT all cards to the app API")
    dump_p = sub.add_parser("dump", help="Dump current KOReader DB cards to stdout")
    dump_p.add_argument("--format", choices=["json", "csv"], default="json")
    sub.add_parser("status", help="Show tracked card count and outbox status")
    imp_p = sub.add_parser("import-clippings", help="One-time import of short highlights from Kindle My Clippings.txt")
    imp_p.add_argument("file", type=Path, help="Path to My Clippings.txt")
    imp_p.add_argument("--max-words", type=int, default=3, help="Maximum word count to import (default: 3)")
    imp_p.add_argument("--dry-run", action="store_true", help="Print matching words without calling the app API")

    args = parser.parse_args(argv)
    settings = Settings()
    logging.basicConfig(
        level=getattr(logging, settings.log_level.upper(), logging.INFO),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )

    cmd = args.command or "run"
    if cmd == "run":
        return _cmd_run(settings)
    if cmd == "once":
        return _cmd_once(settings)
    if cmd == "resync":
        return _cmd_resync(settings)
    if cmd == "dump":
        return _cmd_dump(settings, args.format)
    if cmd == "status":
        return _cmd_status(settings)
    if cmd == "import-clippings":
        return _cmd_import_clippings(settings, args.file, args.max_words, args.dry_run)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())

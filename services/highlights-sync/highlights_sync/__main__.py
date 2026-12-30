from __future__ import annotations

import argparse
import json
import logging
import signal
import threading
import time
from pathlib import Path

from watchdog.events import FileSystemEvent, FileSystemEventHandler
from watchdog.observers import Observer

from .config import Settings
from .notes import ShelfNotes
from .shelf import ShelfSender
from .syncer import HighlightsSyncer

logger = logging.getLogger("highlights_sync")


class _JsonChangeHandler(FileSystemEventHandler):
    def __init__(self, dirty_event: threading.Event) -> None:
        self._dirty_event = dirty_event

    def on_any_event(self, event: FileSystemEvent) -> None:
        if event.is_directory:
            return
        paths = [Path(event.src_path).name]
        dest = getattr(event, "dest_path", None)
        if dest:
            paths.append(Path(dest).name)
        if any(name.endswith(".json") for name in paths):
            self._dirty_event.set()


def _make_shelf_sender(settings: Settings, syncer: HighlightsSyncer) -> ShelfSender | None:
    if not settings.shelf_api_url or not settings.shelf_api_token:
        return None
    return ShelfSender(
        source_dir=settings.highlights_source_dir,
        api_url=settings.shelf_api_url,
        token=settings.shelf_api_token,
        describe=syncer.describe,
        ticked=syncer.ticked,
    )


def _make_shelf_notes(settings: Settings, syncer: HighlightsSyncer) -> ShelfNotes | None:
    if not settings.shelf_api_url or not settings.shelf_api_token:
        return None
    return ShelfNotes(output_root=syncer.output_root, api_url=settings.shelf_api_url, token=settings.shelf_api_token, note_of_reader_book=syncer.note_of)


def _cmd_run(settings: Settings) -> int:
    syncer = HighlightsSyncer(
        source_dir=settings.highlights_source_dir,
        vault_dir=settings.obsidian_vault_dir,
        highlights_subdir=settings.highlights_subdir,
    )
    stop_event = threading.Event()
    dirty_event = threading.Event()
    shelf = _make_shelf_sender(settings, syncer)
    notes = _make_shelf_notes(settings, syncer)
    logger.info("Sending books to shelf: %s", "on" if shelf else "off")

    def _sync(force: bool = False) -> None:
        syncer.sync_all(force=force)
        # Obsidian first: shelf being away never holds it back.
        sent = shelf.send_changed(should_stop=stop_event.is_set) if shelf is not None else 0
        if notes is not None:
            if sent:
                notes.ask_soon()
            notes.sync()

    def _handle_signal(signum: int, _frame: object) -> None:
        logger.info("Received signal %d; shutting down", signum)
        stop_event.set()

    signal.signal(signal.SIGTERM, _handle_signal)
    signal.signal(signal.SIGINT, _handle_signal)

    observer: Observer | None = None
    watch_dir = settings.highlights_source_dir
    if watch_dir.exists():
        observer = Observer()
        observer.schedule(_JsonChangeHandler(dirty_event), str(watch_dir), recursive=False)
        observer.start()
        logger.info("Watching %s for highlight JSON files", watch_dir)
    else:
        logger.info(
            "Watch directory %s does not exist yet; polling every %ds",
            watch_dir,
            settings.poll_interval_seconds,
        )

    try:
        _sync(force=True)
        last_poll = time.monotonic()

        while not stop_event.is_set():
            triggered = dirty_event.wait(timeout=5)
            if stop_event.is_set():
                break

            now_mono = time.monotonic()
            if triggered:
                dirty_event.clear()
                time.sleep(1.0)
                _sync()
                last_poll = time.monotonic()
            elif (now_mono - last_poll) >= settings.poll_interval_seconds:
                if observer is None and watch_dir.exists():
                    observer = Observer()
                    observer.schedule(_JsonChangeHandler(dirty_event), str(watch_dir), recursive=False)
                    observer.start()
                    logger.info("Started watching %s", watch_dir)
                _sync()
                last_poll = now_mono
    finally:
        if observer is not None:
            observer.stop()
            observer.join(timeout=5)
    return 0


def _cmd_once(settings: Settings) -> int:
    syncer = HighlightsSyncer(
        source_dir=settings.highlights_source_dir,
        vault_dir=settings.obsidian_vault_dir,
        highlights_subdir=settings.highlights_subdir,
    )
    res = syncer.sync_all(force=True)
    shelf = _make_shelf_sender(settings, syncer)
    sent = {"sent_to_shelf": shelf.send_changed()} if shelf else {}
    notes = _make_shelf_notes(settings, syncer)
    if notes is not None:
        sent["notes_from_shelf"] = notes.sync()
    print(json.dumps({**res.__dict__, **sent}, indent=2))
    return 0


def _cmd_import_clippings(
    settings: Settings,
    clippings_path: Path,
    output_dir: Path | None,
    exclude_max_words: int,
) -> int:
    from .clippings import parse_clippings_for_obsidian

    vault_dir = output_dir or settings.obsidian_vault_dir
    syncer = HighlightsSyncer(
        source_dir=settings.highlights_source_dir,
        vault_dir=vault_dir,
        highlights_subdir=settings.highlights_subdir,
    )
    books = parse_clippings_for_obsidian(clippings_path, exclude_max_words=exclude_max_words)
    files_written = 0
    for book in books:
        written, _ = syncer.sync_book(book, managed=False)
        files_written += written
    print(
        json.dumps(
            {
                "books": len(books),
                "files_written": files_written,
                "output_dir": str(syncer.output_root),
            },
            indent=2,
        )
    )
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="highlights_sync",
        description="KOReader highlights to Obsidian Markdown sync service",
    )
    sub = parser.add_subparsers(dest="command")
    sub.add_parser("run", help="Run continuous watcher + polling loop (default)")
    sub.add_parser("once", help="Run a single sync pass")
    imp_p = sub.add_parser("import-clippings", help="One-time export of Kindle My Clippings.txt to Obsidian Markdown")
    imp_p.add_argument("file", type=Path, help="Path to My Clippings.txt")
    imp_p.add_argument("--output", type=Path, default=None, help="Output vault directory (default: OBSIDIAN_VAULT_DIR)")
    imp_p.add_argument(
        "--exclude-max-words",
        type=int,
        default=3,
        help="Exclude note-less highlights with <= N words (default: 3, sent to Nook instead)",
    )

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
    if cmd == "import-clippings":
        return _cmd_import_clippings(settings, args.file, args.output, args.exclude_max_words)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())

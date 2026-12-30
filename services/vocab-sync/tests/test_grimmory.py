from __future__ import annotations

from pathlib import Path
from urllib.parse import quote

import httpx
import respx

from vocab_sync.app_client import AppClient
from vocab_sync.grimmory import GrimmoryLanguageResolver, canonicalize_book_language
from vocab_sync.models import external_id_for_word
from vocab_sync.pipeline import VocabSyncPipeline
from vocab_sync.state import StateStore
from tests.conftest import create_koreader_db

OPDS_FEED_TEMPLATE = """<?xml version="1.0" encoding="UTF-8"?>
<feed xmlns="http://www.w3.org/2005/Atom" xmlns:dc="http://purl.org/dc/elements/1.1/">
  {entries}
</feed>
"""


def _entry(title: str, language: str | None) -> str:
    lang_tag = f"<dc:language>{language}</dc:language>" if language else ""
    return f"<entry><title>{title}</title>{lang_tag}</entry>"


def test_canonicalize_book_language():
    assert canonicalize_book_language("en") == "en"
    assert canonicalize_book_language("English") == "en"
    assert canonicalize_book_language("pt_br") == "pt-BR"
    assert canonicalize_book_language("Brazilian Portuguese") == "pt-BR"
    assert canonicalize_book_language("por") == "pt"
    assert canonicalize_book_language("ja") == "ja"
    assert canonicalize_book_language("") is None


@respx.mock
def test_grimmory_resolver_exact_author_strip_and_cache(tmp_path: Path):
    state = StateStore(tmp_path / "state.sqlite3")
    feed = OPDS_FEED_TEMPLATE.format(
        entries=_entry("Die with Zero", "en") + _entry("Todo Dia a Mesma Noite", "pt-BR")
    )
    route = respx.get("https://books.example.com/api/v1/opds/catalog").mock(
        return_value=httpx.Response(200, text=feed)
    )
    resolver = GrimmoryLanguageResolver(
        state=state,
        opds_url="https://books.example.com/api/v1/opds",
        username="opdsuser",
        password="secret",
    )
    try:
        assert resolver.resolve("Die with Zero - Bill Perkins") == "en"
        assert resolver.resolve("Die with Zero - Bill Perkins") == "en"
        assert resolver.resolve("Todo Dia a Mesma Noite") == "pt-BR"
    finally:
        resolver.close()
        state.close()

    assert route.call_count == 2


@respx.mock
def test_grimmory_resolver_returns_none_when_ambiguous(tmp_path: Path):
    state = StateStore(tmp_path / "state.sqlite3")
    feed = OPDS_FEED_TEMPLATE.format(
        entries=_entry("Dune", "en") + _entry("Dune", "pt-BR")
    )
    respx.get("https://books.example.com/api/v1/opds/catalog").mock(
        return_value=httpx.Response(200, text=feed)
    )
    resolver = GrimmoryLanguageResolver(
        state=state,
        opds_url="https://books.example.com/api/v1/opds",
    )
    try:
        assert resolver.resolve("Dune") is None
    finally:
        resolver.close()
        state.close()


@respx.mock
def test_pipeline_sends_deterministic_language_without_definitions(tmp_path: Path):
    db_path = create_koreader_db(
        tmp_path / "vocabulary_builder.sqlite3",
        [
            {
                "word": "saudade",
                "create_time": 1733000000,
                "prev_context": "Senti uma",
                "next_context": "imensa.",
                "highlight": "saudade",
                "book": "Todo Dia a Mesma Noite",
            }
        ],
    )
    state = StateStore(tmp_path / "state.sqlite3")
    book_languages = GrimmoryLanguageResolver(
        state=state,
        opds_url="https://books.example.com/api/v1/opds",
        username="u",
        password="p",
    )
    app_client = AppClient(base_url="http://nook.lan/api", token="tok")
    pipeline = VocabSyncPipeline(
        vocab_db_path=db_path,
        state=state,
        app_client=app_client,
        book_languages=book_languages,
    )

    respx.get("https://books.example.com/api/v1/opds/catalog").mock(
        return_value=httpx.Response(
            200,
            text=OPDS_FEED_TEMPLATE.format(entries=_entry("Todo Dia a Mesma Noite", "pt-BR")),
        )
    )
    card_id = external_id_for_word("saudade")
    put_route = respx.put(f"http://nook.lan/api/cards/{quote(card_id, safe='')}").mock(
        return_value=httpx.Response(201)
    )

    try:
        sync_res, flush_res = pipeline.run_once(force_db=True)
    finally:
        app_client.close()
        book_languages.close()
        state.close()

    assert sync_res.enqueued_upserts == 1
    assert flush_res.delivered == 1
    sent_json = put_route.calls[0].request.content.decode("utf-8")
    assert '"language": "pt-BR"' in sent_json or '"language":"pt-BR"' in sent_json
    assert '"definition"' not in sent_json

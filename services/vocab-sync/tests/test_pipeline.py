from __future__ import annotations

from pathlib import Path
from urllib.parse import quote

import httpx
import respx

from vocab_sync.app_client import AppClient
from vocab_sync.models import external_id_for_word
from vocab_sync.pipeline import VocabSyncPipeline
from vocab_sync.state import StateStore
from tests.conftest import create_koreader_db


@respx.mock
def test_end_to_end_backfill_update_delete_and_offline_outbox(tmp_path: Path, sample_rows):
    db_path = create_koreader_db(tmp_path / "vocabulary_builder.sqlite3", sample_rows)
    state = StateStore(tmp_path / "state.sqlite3")
    app_client = AppClient(base_url="http://myapp.lan/api", token="tok")
    pipeline = VocabSyncPipeline(
        vocab_db_path=db_path,
        state=state,
        app_client=app_client,
        retry_interval_seconds=60,
    )

    eph_id = external_id_for_word("ephemeral")
    lac_id = external_id_for_word("laconic")
    son_id = external_id_for_word("sonder")

    put_eph = respx.put(f"http://myapp.lan/api/cards/{quote(eph_id, safe='')}").mock(
        return_value=httpx.Response(201)
    )
    put_lac = respx.put(f"http://myapp.lan/api/cards/{quote(lac_id, safe='')}").mock(
        return_value=httpx.Response(201)
    )
    del_lac = respx.delete(f"http://myapp.lan/api/cards/{quote(lac_id, safe='')}").mock(
        return_value=httpx.Response(204)
    )

    try:
        # 1. Backfill both words
        s1, f1 = pipeline.run_once(force_db=True)
        assert s1.enqueued_upserts == 2
        assert s1.enqueued_deletes == 0
        assert f1.delivered == 2
        assert put_eph.call_count == 1
        assert put_lac.call_count == 1

        # 2. Second run with unchanged DB does nothing
        s2, f2 = pipeline.run_once()
        assert s2.skipped is True
        assert f2.delivered == 0

        # 3. Re-lookup ephemeral, delete laconic, add sonder while app is offline for sonder
        put_son = respx.put(f"http://myapp.lan/api/cards/{quote(son_id, safe='')}").mock(
            side_effect=[httpx.ConnectError("app offline"), httpx.Response(201), httpx.Response(201)]
        )
        updated_rows = [
            {
                "word": "ephemeral",
                "create_time": 1733100000,
                "prev_context": "A new",
                "next_context": "moment.",
                "highlight": "ephemeral",
                "book": "Another Book",
            },
            {
                "word": "sonder",
                "create_time": 1733100500,
                "prev_context": None,
                "next_context": None,
                "highlight": None,
                "book": "Another Book",
            },
        ]
        db_path.unlink()
        create_koreader_db(db_path, updated_rows)

        s3, f3 = pipeline.run_once(force_db=True)
        assert s3.enqueued_upserts == 2
        assert s3.enqueued_deletes == 1
        assert f3.delivered == 2
        assert f3.retried == 1
        assert put_eph.call_count == 2
        assert del_lac.call_count == 1
        assert put_son.call_count == 1
        assert state.get_status()["pending_outbox"] == 1

        # 4. Once app comes back online and backoff elapses, outbox flushes sonder
        f4 = pipeline.flush_outbox(now=9999999999.0)
        assert f4.delivered == 1
        assert put_son.call_count == 2
        assert state.get_status()["pending_outbox"] == 0

        # 5. Full resync clears tracked hashes and re-PUTs every current card
        cleared = state.clear_tracked_cards()
        assert cleared == 2
        s5, f5 = pipeline.run_once(force_db=True)
        assert s5.enqueued_upserts == 2
        assert f5.delivered == 2
        assert put_eph.call_count == 3
        assert put_son.call_count == 3
    finally:
        app_client.close()
        state.close()

from __future__ import annotations

import httpx
import respx

from vocab_sync.app_client import AppClient


@respx.mock
def test_upsert_sends_bearer_and_encoded_id():
    ext_id = "koreader:abc123"
    route = respx.put("http://myapp.lan/api/cards/koreader%3Aabc123").mock(
        return_value=httpx.Response(201, json={"status": "created"})
    )
    client = AppClient(base_url="http://myapp.lan/api", token="secret-token")
    try:
        res = client.upsert_card(ext_id, {"external_id": ext_id, "word": "test"})
    finally:
        client.close()

    assert res.ok is True
    assert route.called
    assert route.calls[0].request.headers["Authorization"] == "Bearer secret-token"


@respx.mock
def test_custom_auth_header():
    ext_id = "koreader:abc123"
    route = respx.delete("http://myapp.lan/api/cards/koreader%3Aabc123").mock(
        return_value=httpx.Response(404)
    )
    client = AppClient(
        base_url="http://myapp.lan/api",
        token="raw-key",
        auth_header="X-API-Key",
    )
    try:
        res = client.delete_card(ext_id)
    finally:
        client.close()

    # 404 on delete is treated as idempotent success
    assert res.ok is True
    assert route.calls[0].request.headers["X-API-Key"] == "raw-key"


@respx.mock
def test_500_is_retryable_and_422_is_not():
    ext_id = "koreader:abc123"
    respx.put("http://myapp.lan/api/cards/koreader%3Aabc123").mock(
        side_effect=[httpx.Response(502, text="bad gateway"), httpx.Response(422, text="invalid")]
    )
    client = AppClient(base_url="http://myapp.lan/api", token="t")
    try:
        r1 = client.upsert_card(ext_id, {})
        r2 = client.upsert_card(ext_id, {})
    finally:
        client.close()

    assert r1.ok is False and r1.retryable is True
    assert r2.ok is False and r2.retryable is False

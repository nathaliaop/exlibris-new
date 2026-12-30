from __future__ import annotations

from dataclasses import dataclass
from typing import Any
from urllib.parse import quote

import httpx


@dataclass(frozen=True)
class DeliveryResult:
    ok: bool
    retryable: bool = False
    error: str | None = None


class AppClient:
    """HTTP client for the personal flashcard app sync API."""

    def __init__(
        self,
        base_url: str,
        token: str,
        auth_header: str = "Authorization",
        timeout: float = 15.0,
        client: httpx.Client | None = None,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.token = token
        self.auth_header = auth_header
        self._client = client or httpx.Client(timeout=timeout)
        self._owns_client = client is None

    def close(self) -> None:
        if self._owns_client:
            self._client.close()

    def _headers(self) -> dict[str, str]:
        headers: dict[str, str] = {"Accept": "application/json"}
        if self.token:
            if self.auth_header.lower() == "authorization":
                headers["Authorization"] = f"Bearer {self.token}"
            else:
                headers[self.auth_header] = self.token
        return headers

    def _card_url(self, external_id: str) -> str:
        return f"{self.base_url}/cards/{quote(external_id, safe='')}"

    def upsert_card(self, external_id: str, payload: dict[str, Any]) -> DeliveryResult:
        try:
            response = self._client.put(
                self._card_url(external_id),
                json=payload,
                headers=self._headers(),
            )
        except httpx.HTTPError as exc:
            return DeliveryResult(ok=False, retryable=True, error=str(exc))

        if 200 <= response.status_code < 300:
            return DeliveryResult(ok=True)
        if response.status_code in (400, 422):
            return DeliveryResult(
                ok=False,
                retryable=False,
                error=f"HTTP {response.status_code}: {response.text[:200]}",
            )
        return DeliveryResult(
            ok=False,
            retryable=True,
            error=f"HTTP {response.status_code}: {response.text[:200]}",
        )

    def delete_card(self, external_id: str) -> DeliveryResult:
        try:
            response = self._client.delete(
                self._card_url(external_id),
                headers=self._headers(),
            )
        except httpx.HTTPError as exc:
            return DeliveryResult(ok=False, retryable=True, error=str(exc))

        if 200 <= response.status_code < 300 or response.status_code == 404:
            return DeliveryResult(ok=True)
        if response.status_code in (400, 422):
            return DeliveryResult(
                ok=False,
                retryable=False,
                error=f"HTTP {response.status_code}: {response.text[:200]}",
            )
        return DeliveryResult(
            ok=False,
            retryable=True,
            error=f"HTTP {response.status_code}: {response.text[:200]}",
        )

"""Async HTTP client and webhook verifier for IVAS SMS Developer API v1."""

from __future__ import annotations

import hashlib
import hmac
import os
import time
from typing import Any

import httpx


class IVASError(Exception):
    def __init__(self, status_code: int, message: str) -> None:
        self.status_code = status_code
        self.message = message
        super().__init__(f"IVAS API {status_code}: {message}")


class IVASClient:
    """Wrapper for IVAS SMS API v1 (https://www.ivasms.com/api/v1)."""

    def __init__(self, client: httpx.AsyncClient) -> None:
        self.client = client
        self.api_key = os.getenv("IVAS_API_KEY", "").strip()
        self.base_url = os.getenv("IVAS_API_BASE_URL", "https://www.ivasms.com/api/v1").strip().rstrip("/")
        self.webhook_secret = os.getenv("IVAS_WEBHOOK_SECRET", "").strip()

    @property
    def is_configured(self) -> bool:
        return bool(self.api_key)

    def _headers(self) -> dict[str, str]:
        return {
            "Authorization": f"Bearer {self.api_key}",
            "Accept": "application/json",
        }

    async def _get(self, path: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        if not self.api_key:
            raise IVASError(401, "IVAS_API_KEY is not set")
        url = f"{self.base_url}/{path.lstrip('/')}"
        try:
            resp = await self.client.get(url, headers=self._headers(), params=params, timeout=20.0)
            data = resp.json() if resp.content else {}
        except (httpx.HTTPError, ValueError) as exc:
            raise IVASError(502, str(exc)) from exc

        if resp.status_code >= 400 or (isinstance(data, dict) and data.get("success") is False):
            err = data.get("error") if isinstance(data, dict) else None
            msg = str(err.get("message") if isinstance(err, dict) else (data.get("message") or resp.text[:200]))
            raise IVASError(resp.status_code, msg)

        return data if isinstance(data, dict) else {"data": data}

    async def get_numbers(self, page: int = 1, per_page: int = 100, range_name: str | None = None) -> dict[str, Any]:
        params: dict[str, Any] = {"page": page, "per_page": min(per_page, 100)}
        if range_name:
            params["range_name"] = range_name
        return await self._get("/numbers", params=params)

    async def get_messages(
        self,
        number: str | None = None,
        start_date: str | None = None,
        end_date: str | None = None,
        per_page: int = 200,
    ) -> dict[str, Any]:
        params: dict[str, Any] = {"per_page": min(per_page, 200)}
        if number:
            params["number"] = number
        if start_date:
            params["start_date"] = start_date
        if end_date:
            params["end_date"] = end_date
        return await self._get("/messages", params=params)

    async def get_statistics(self, group_by: str = "day") -> dict[str, Any]:
        return await self._get("/statistics", params={"group_by": group_by})

    def verify_webhook_signature(self, timestamp: str, signature: str, raw_body: bytes) -> bool:
        """Verify X-IVAS-Signature = sha256=<HMAC_SHA256(timestamp + '.' + raw_body)>."""
        if not self.webhook_secret:
            return True
        try:
            ts_int = int(timestamp)
        except (TypeError, ValueError):
            return False
        if abs(int(time.time()) - ts_int) > 300:
            return False
        signed_payload = f"{timestamp}.".encode("utf-8") + raw_body
        expected = "sha256=" + hmac.new(
            self.webhook_secret.encode("utf-8"),
            signed_payload,
            hashlib.sha256,
        ).hexdigest()
        return hmac.compare_digest(expected, signature.strip())

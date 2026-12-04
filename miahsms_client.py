"""Async client for MiahSMS Bot API (https://miahsms.com/bot/)."""

from __future__ import annotations

import logging
import os
from typing import Any

import httpx

logger = logging.getLogger("mk-telegram-bot")


class MiahSMSError(Exception):
    def __init__(self, status_code: int, message: str, meta_code: int | None = None) -> None:
        self.status_code = status_code
        self.message = message
        self.meta_code = meta_code
        super().__init__(f"MiahSMS API error {status_code}: {message}")


class MiahSMSClient:
    def __init__(
        self,
        client: httpx.AsyncClient,
        api_key: str | None = None,
        base_url: str | None = None,
    ) -> None:
        self.client = client
        self.api_key = (api_key or os.getenv("MIAHSMS_API_KEY", "")).strip()
        self.base_url = (
            base_url or os.getenv("MIAHSMS_API_BASE_URL", "https://miahsms.com/bot")
        ).strip().rstrip("/")

    @property
    def is_configured(self) -> bool:
        return bool(self.api_key)

    def _headers(self) -> dict[str, str]:
        return {
            "X-API-Key": self.api_key,
            "Accept": "application/json",
            "Content-Type": "application/json",
        }

    async def _request(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        json_body: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        if not self.api_key:
            raise MiahSMSError(401, "MIAHSMS_API_KEY is not configured")
        url = f"{self.base_url}/{path.lstrip('/')}"
        resp: httpx.Response | None = None
        for attempt in range(2):
            try:
                resp = await self.client.request(
                    method,
                    url,
                    headers=self._headers(),
                    params=params,
                    json=json_body,
                    timeout=20.0,
                )
                break
            except httpx.RemoteProtocolError as exc:
                if attempt == 0:
                    continue
                raise MiahSMSError(503, f"Network error: {exc}") from exc
            except httpx.HTTPError as exc:
                raise MiahSMSError(503, f"Network error: {exc}") from exc
        assert resp is not None

        try:
            data = resp.json()
        except ValueError as exc:
            raise MiahSMSError(resp.status_code, resp.text[:200] or "Invalid JSON") from exc

        if resp.status_code >= 400:
            msg = ""
            if isinstance(data, dict):
                msg = str(data.get("message") or data.get("error") or data)
            raise MiahSMSError(resp.status_code, msg or f"HTTP {resp.status_code}")

        if not isinstance(data, dict):
            return {"data": data}
        return data

    async def get_number(self, range_code: str) -> dict[str, Any]:
        """POST /api/getnum — allocate one number for a range (trailing XXX required)."""
        rng = range_code.strip().upper()
        if not rng.endswith("XXX"):
            rng = f"{rng}XXX"
        res = await self._request("POST", "/api/getnum", json_body={"range": rng})
        meta = res.get("meta") or {}
        meta_code = int(meta.get("code") or 0) if str(meta.get("code") or "").isdigit() else None
        data = res.get("data")
        if meta_code == 2946 or not isinstance(data, dict) or not (data.get("full_number") or data.get("no_plus_number")):
            msg = str(res.get("message") or "Out of stock")
            raise MiahSMSError(404, msg, meta_code=meta_code or 2946)
        return data

    async def live_access(self) -> dict[str, Any]:
        """GET /api/liveaccess — active services and ranges."""
        return await self._request("GET", "/api/liveaccess")

    async def success_otp_info(self) -> dict[str, Any]:
        """GET /api/success-otp-info — recent successful OTPs."""
        return await self._request("GET", "/api/success-otp-info")

    async def live_console(self, since: int = 0, limit: int = 55) -> dict[str, Any]:
        """GET /api/live-console — incremental real-time OTP stream."""
        params: dict[str, Any] = {"since": max(0, int(since)), "limit": max(1, min(200, int(limit)))}
        return await self._request("GET", "/api/live-console", params=params)

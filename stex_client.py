"""Async client for STEX SMS Public API (https://stexsms.com)."""

from __future__ import annotations

import logging
import os
from typing import Any

import httpx

logger = logging.getLogger("mk-telegram-bot")

DEFAULT_STEX_BASE_URL = "https://api.2oo9.cloud/MXS47FLFX0U/tness/@public/api"
DEFAULT_VOLTX_BASE_URL = "https://api.2oo9.cloud/MXS47FLFX0U/tnevs/@public/api"


class StexSMSError(Exception):
    def __init__(self, status_code: int, message: str, meta_code: int | None = None, provider: str = "StexSMS") -> None:
        self.status_code = status_code
        self.message = message
        self.meta_code = meta_code
        super().__init__(f"{provider} API error {status_code}: {message}")


class StexSMSClient:
    def __init__(
        self,
        client: httpx.AsyncClient,
        api_key: str | None = None,
        base_url: str | None = None,
        origin_url: str = "https://stexsms.com",
        provider_label: str = "StexSMS",
    ) -> None:
        self.client = client
        self.api_key = (os.getenv("STEX_API_KEY", "") if api_key is None else api_key).strip()
        self.base_url = (
            os.getenv("STEX_API_BASE_URL", DEFAULT_STEX_BASE_URL) if base_url is None else base_url
        ).strip().rstrip("/")
        self.origin_url = origin_url.rstrip("/")
        self.provider_label = provider_label

    @property
    def is_configured(self) -> bool:
        return bool(self.api_key and self.base_url)

    def _headers(self, has_body: bool = False) -> dict[str, str]:
        hdrs = {
            "mauthapi": self.api_key,
            "Accept": "application/json",
            "Origin": self.origin_url,
            "Referer": f"{self.origin_url}/",
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
        }
        if has_body:
            hdrs["Content-Type"] = "application/json"
        return hdrs

    async def _request(
        self,
        method: str,
        path: str,
        *,
        json_body: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        if not self.api_key:
            raise StexSMSError(401, "STEX_API_KEY is not configured")
        url = f"{self.base_url}/{path.lstrip('/')}"
        resp: httpx.Response | None = None
        for attempt in range(2):
            try:
                resp = await self.client.request(
                    method,
                    url,
                    headers=self._headers(has_body=json_body is not None),
                    json=json_body,
                    timeout=20.0,
                )
                break
            except httpx.RemoteProtocolError as exc:
                if attempt == 0:
                    continue
                raise StexSMSError(503, f"Network error: {exc}") from exc
            except httpx.HTTPError as exc:
                raise StexSMSError(503, f"Network error: {exc}") from exc
        assert resp is not None

        try:
            data = resp.json()
        except ValueError as exc:
            raise StexSMSError(resp.status_code, resp.text[:200] or "Invalid JSON") from exc

        if resp.status_code >= 400:
            msg = ""
            if isinstance(data, dict):
                msg = str(data.get("message") or data.get("error") or data)
            raise StexSMSError(resp.status_code, msg or f"HTTP {resp.status_code}")

        if not isinstance(data, dict):
            return {"data": data}
        return data

    @staticmethod
    def _clean_rid(range_code: str) -> str:
        """STEX POST /getnum expects range digits WITHOUT trailing XXX (e.g. 26134)."""
        rng = str(range_code or "").strip().upper()
        while rng.endswith("X"):
            rng = rng[:-1]
        return rng

    async def get_number(self, range_code: str) -> dict[str, Any]:
        """POST /getnum — allocate one number for a range."""
        rid = self._clean_rid(range_code)
        res = await self._request("POST", "/getnum", json_body={"rid": rid})
        meta = res.get("meta") or {}
        meta_code = int(meta.get("code") or 0) if str(meta.get("code") or "").isdigit() else None
        data = res.get("data")
        if (
            meta_code == 2946
            or str(meta.get("status") or "").lower() == "not_found"
            or not isinstance(data, dict)
            or not (data.get("full_number") or data.get("no_plus_number"))
        ):
            msg = str(res.get("message") or "Out of stock")
            raise StexSMSError(404, msg, meta_code=meta_code or 2946)
        return data

    async def live_access(self) -> dict[str, Any]:
        """GET /liveaccess — active services and ranges."""
        return await self._request("GET", "/liveaccess")

    async def success_otp(self) -> dict[str, Any]:
        """GET /success-otp — last 50 successful OTPs for your allocated numbers."""
        return await self._request("GET", "/success-otp")

    async def console(self) -> dict[str, Any]:
        """GET /console — global live feed of recent hits (last 15 minutes)."""
        return await self._request("GET", "/console")

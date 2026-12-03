"""Async HTTP client for Voltx SMS Public API."""

from __future__ import annotations

import os
from typing import Any

import httpx


class VoltxError(Exception):
    def __init__(self, status_code: int, message: str) -> None:
        self.status_code = status_code
        self.message = message
        super().__init__(f"Voltx API {status_code}: {message}")


class VoltxClient:
    """Async wrapper for Voltx SMS @public/api endpoints."""

    def __init__(self, client: httpx.AsyncClient) -> None:
        self.client = client
        self.api_key = os.getenv("VOLTX_API_KEY", "").strip()
        self.base_url = os.getenv(
            "VOLTX_API_BASE_URL",
            "https://api1.2009.cloud/MXS47FLFX8U/tnevs/@public/api",
        ).strip().rstrip("/")

    @property
    def is_configured(self) -> bool:
        return bool(self.api_key)

    def _headers(self) -> dict[str, str]:
        return {
            "mauthapi": self.api_key,
            "Accept": "application/json",
        }

    async def _request(
        self,
        method: str,
        path: str,
        json_body: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        if not self.api_key:
            raise VoltxError(401, "VOLTX_API_KEY is not set")
        url = f"{self.base_url}/{path.lstrip('/')}"
        try:
            resp = await self.client.request(
                method,
                url,
                headers=self._headers(),
                json=json_body,
                timeout=20.0,
            )
        except httpx.HTTPError as exc:
            raise VoltxError(502, f"Network error: {exc}") from exc

        try:
            data = resp.json()
        except ValueError as exc:
            raise VoltxError(resp.status_code, resp.text[:200]) from exc

        meta = data.get("meta") if isinstance(data, dict) else None
        meta_code = int(meta.get("code", resp.status_code)) if isinstance(meta, dict) else resp.status_code
        meta_status = str(meta.get("status", "")).lower() if isinstance(meta, dict) else ""

        if resp.status_code >= 400 or meta_code >= 400 or meta_status in ("error", "not_found"):
            msg = str(data.get("message") or data.get("detail") or f"HTTP {meta_code}") if isinstance(data, dict) else str(data)
            raise VoltxError(meta_code, msg)

        return data if isinstance(data, dict) else {"data": data}

    async def get_number(self, rid: str) -> dict[str, Any]:
        """Allocate one number from a range (rid = digits without trailing XXX)."""
        clean_rid = str(rid or "").strip().upper().rstrip("X")
        res = await self._request("POST", "/getnum", json_body={"rid": clean_rid})
        return res.get("data") or {}

    async def live_access(self) -> list[dict[str, Any]]:
        """Return recently-active services and their ranges (cached 60s server-side)."""
        res = await self._request("GET", "/liveaccess")
        data = res.get("data") or {}
        return list(data.get("services") or [])

    async def success_otp(self) -> list[dict[str, Any]]:
        """Return own last 50 successful OTPs (cached 5s server-side)."""
        res = await self._request("GET", "/success-otp")
        data = res.get("data") or {}
        return list(data.get("otps") or [])

    async def console(self) -> list[dict[str, Any]]:
        """Return global live feed of recent hits (last 15m, cached 5s server-side)."""
        res = await self._request("GET", "/console")
        data = res.get("data") or {}
        return list(data.get("hits") or [])

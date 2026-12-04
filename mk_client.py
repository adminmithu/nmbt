"""Async client for MK Network API v3 (https://mknetworkbd.com/api/v3/public)."""

from __future__ import annotations

import logging
import os
from typing import Any

import httpx

logger = logging.getLogger("mk-telegram-bot")


class MKNetworkError(Exception):
    """Raised when MK Network API returns an error response."""

    def __init__(self, status_code: int, message: str) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.message = message


def normalize_mk_base_url(url: str) -> str:
    """Normalize an MK Network domain or API URL to its /api/v3/public base."""
    u = str(url or "").strip().rstrip("/")
    if not u:
        return "https://v1mknetwork.com/api/v3/public"
    if not u.startswith(("http://", "https://")):
        u = f"https://{u}"
    if "/api/" not in u:
        u = f"{u}/api/v3/public"
    return u


class MKNetworkClient:
    """Wrapper for MK Network Developer API v3."""

    def __init__(self, client: httpx.AsyncClient) -> None:
        self.client = client
        raw = os.getenv("MK_API_BASE_URL", "https://v1mknetwork.com/api/v3/public").strip()
        self.base_url = normalize_mk_base_url(raw)
        self.api_key = os.getenv("MK_API_KEY", "").strip()

    def set_base_url(self, url: str) -> str:
        self.base_url = normalize_mk_base_url(url)
        return self.base_url

    @property
    def is_configured(self) -> bool:
        return bool(self.api_key and self.base_url)

    def _headers(self) -> dict[str, str]:
        return {
            "mknetwork-key": self.api_key,
            "Content-Type": "application/json",
            "Accept": "application/json",
        }

    async def _request(
        self,
        method: str,
        path: str,
        params: dict[str, Any] | None = None,
        json_body: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        if not self.is_configured:
            raise MKNetworkError(401, "MK_API_KEY is not configured in .env")

        url = f"{self.base_url}/{path.lstrip('/')}"
        try:
            resp = await self.client.request(
                method,
                url,
                headers=self._headers(),
                params=params,
                json=json_body,
                timeout=20.0,
            )
            payload = resp.json() if resp.content else {}
        except (httpx.HTTPError, ValueError) as exc:
            raise MKNetworkError(500, str(exc)) from exc

        if resp.status_code >= 400:
            msg = str(payload.get("message") or resp.text or f"HTTP {resp.status_code}")
            raise MKNetworkError(resp.status_code, msg)

        return payload.get("data") if isinstance(payload.get("data"), dict) else payload

    async def whoami(self) -> dict[str, Any]:
        return await self._request("GET", "/whoami")

    async def access_list(
        self,
        country: str | None = None,
        operator: str | None = None,
        q: str | None = None,
        health: str | None = None,
        limit: int = 500,
        offset: int = 0,
    ) -> dict[str, Any]:
        params: dict[str, Any] = {"limit": min(limit, 500), "offset": offset}
        if country:
            params["country"] = country
        if operator:
            params["operator"] = operator
        if q:
            params["q"] = q
        if health:
            params["health"] = health
        return await self._request("GET", "/access_list", params=params)

    async def radar(
        self,
        q: str | None = None,
        limit: int = 200,
        charts: bool = True,
    ) -> dict[str, Any]:
        params: dict[str, Any] = {
            "limit": min(limit, 200),
            "charts": "true" if charts else "false",
        }
        if q:
            params["q"] = q
        return await self._request("GET", "/radar", params=params)

    async def get_number(self, range_code: str) -> dict[str, Any]:
        return await self._request(
            "POST",
            "/getnum/number",
            json_body={"range": range_code.strip()},
        )

    async def check_status(self, request_ids: list[int]) -> dict[str, Any]:
        if not request_ids:
            return {"results": []}
        return await self._request(
            "POST",
            "/check/status",
            json_body={"request_ids": request_ids[:100]},
        )

"""Async HTTP client the MCP tools use to call the MOLi backend REST API.

Centralises auth so every tool benefits from the same behaviour:
  - lazily fetch a short-lived service-account JWT from ``POST /auth/token``
  - cache it and attach it as ``Authorization: Bearer`` on each request
  - on a 401 (token expired or service account rotated), refresh once and retry

Keeping auth here means the tool functions stay declarative and never see a token.
"""
import asyncio
import logging
from typing import Any, Optional

import httpx

from mcp_server import config

log = logging.getLogger(__name__)


class BackendError(Exception):
    """Raised when a backend call fails (after the single auth-refresh retry)."""


class BackendClient:
    def __init__(self) -> None:
        self._client = httpx.AsyncClient(
            base_url=config.BACKEND_BASE_URL,
            timeout=config.BACKEND_TIMEOUT_SECONDS,
        )
        self._token: Optional[str] = None
        self._lock = asyncio.Lock()

    async def _fetch_token(self) -> str:
        resp = await self._client.post(
            "/auth/token",
            data={
                "username": config.MCP_BACKEND_USERNAME,
                "password": config.MCP_BACKEND_PASSWORD,
            },
        )
        if resp.status_code != 200:
            raise BackendError(
                f"取得服務帳號 token 失敗：HTTP {resp.status_code} {resp.text[:160]}"
            )
        return resp.json()["access_token"]

    async def _ensure_token(self) -> str:
        async with self._lock:
            if self._token is None:
                self._token = await self._fetch_token()
            return self._token

    async def _invalidate_token(self) -> None:
        async with self._lock:
            self._token = None

    async def request(self, method: str, path: str, **kwargs: Any) -> Any:
        """Make an authenticated request; refresh+retry once on 401."""
        token = await self._ensure_token()
        resp = await self._client.request(
            method, path, headers={"Authorization": f"Bearer {token}"}, **kwargs
        )

        if resp.status_code == 401:
            log.info("Backend 401 — refreshing service token and retrying once")
            await self._invalidate_token()
            token = await self._ensure_token()
            resp = await self._client.request(
                method, path, headers={"Authorization": f"Bearer {token}"}, **kwargs
            )

        if resp.status_code >= 400:
            raise BackendError(f"{method} {path} → HTTP {resp.status_code}: {resp.text[:200]}")

        if resp.headers.get("content-type", "").startswith("application/json"):
            return resp.json()
        return resp.text

    async def get(self, path: str, **kw: Any) -> Any:
        return await self.request("GET", path, **kw)

    async def post(self, path: str, **kw: Any) -> Any:
        return await self.request("POST", path, **kw)

    async def put(self, path: str, **kw: Any) -> Any:
        return await self.request("PUT", path, **kw)

    async def delete(self, path: str, **kw: Any) -> Any:
        return await self.request("DELETE", path, **kw)


backend = BackendClient()

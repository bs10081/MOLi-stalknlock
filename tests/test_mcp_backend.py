"""Tests for the MCP backend HTTP client: token fetch, 401 auto-refresh+retry,
and error surfacing. Uses httpx.MockTransport so no real server is needed.
"""
import asyncio
import unittest

import httpx

from mcp_server.backend import BackendClient, BackendError


def _client_with(handler) -> BackendClient:
    bc = BackendClient()
    # Swap the internal client for one backed by a mock transport (test-only).
    bc._client = httpx.AsyncClient(base_url="http://test", transport=httpx.MockTransport(handler))
    return bc


class BackendClientTests(unittest.TestCase):
    def test_fetches_token_then_calls_endpoint(self):
        state = {"token_fetches": 0}

        def handler(request: httpx.Request) -> httpx.Response:
            if request.url.path == "/auth/token":
                state["token_fetches"] += 1
                return httpx.Response(200, json={
                    "access_token": f"tok{state['token_fetches']}",
                    "token_type": "bearer", "expires_in": 3600,
                })
            if request.url.path == "/admin/door/status":
                return httpx.Response(200, json={
                    "door_state": "locked",
                    "_auth": request.headers.get("Authorization"),
                })
            return httpx.Response(404, text="nope")

        bc = _client_with(handler)
        res = asyncio.run(bc.get("/admin/door/status"))
        self.assertEqual(res["door_state"], "locked")
        self.assertEqual(res["_auth"], "Bearer tok1")
        self.assertEqual(state["token_fetches"], 1)
        # Second call reuses the cached token (no extra fetch).
        asyncio.run(bc.get("/admin/door/status"))
        self.assertEqual(state["token_fetches"], 1)

    def test_refreshes_on_401_and_retries_once(self):
        state = {"token_fetches": 0}

        def handler(request: httpx.Request) -> httpx.Response:
            if request.url.path == "/auth/token":
                state["token_fetches"] += 1
                return httpx.Response(200, json={
                    "access_token": f"tok{state['token_fetches']}",
                    "token_type": "bearer", "expires_in": 3600,
                })
            # The first (stale) token is rejected; the refreshed one is accepted.
            if request.headers.get("Authorization") == "Bearer tok1":
                return httpx.Response(401, text="expired")
            return httpx.Response(200, json={
                "ok": True, "_auth": request.headers.get("Authorization"),
            })

        bc = _client_with(handler)
        res = asyncio.run(bc.post("/admin/door/unlock"))
        self.assertTrue(res["ok"])
        self.assertEqual(res["_auth"], "Bearer tok2")
        self.assertEqual(state["token_fetches"], 2)  # initial + one refresh

    def test_raises_backend_error_on_persistent_failure(self):
        def handler(request: httpx.Request) -> httpx.Response:
            if request.url.path == "/auth/token":
                return httpx.Response(200, json={
                    "access_token": "t", "token_type": "bearer", "expires_in": 3600,
                })
            return httpx.Response(500, text="boom")

        bc = _client_with(handler)
        with self.assertRaises(BackendError):
            asyncio.run(bc.get("/admin/door/status"))


if __name__ == "__main__":
    unittest.main()

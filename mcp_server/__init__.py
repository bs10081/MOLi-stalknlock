"""Hermes MCP server — a standalone process exposing MOLi door-control tools.

This package talks to the MOLi backend purely over HTTP, so it deliberately does
NOT import ``app.*`` and ships its own minimal dependency set (see
``mcp_server/requirements.txt``). Keeping it decoupled is what lets the modern
``mcp`` SDK (which needs a newer Starlette) coexist with the backend's pinned
FastAPI 0.109 — they run as separate processes/containers.
"""

"""Configuration for the Hermes MCP server.

All values come from environment variables so the process stays 12-factor and
can be configured via Docker secrets / compose env.
"""
import os
import subprocess
from typing import Optional

# --- MCP HTTP binding (Hermes -> this server) -------------------------------
# Bind ONLY to the Tailscale interface. The container runs in network_mode:host,
# so binding 0.0.0.0 would expose door control on every interface (LAN, etc.).
MCP_HOST = os.getenv("MCP_HOST", "").strip()              # explicit override wins
MCP_PORT = int(os.getenv("MCP_PORT", "8002"))
TAILSCALE_INTERFACE = os.getenv("TAILSCALE_INTERFACE", "tailscale0")

# Static bearer token Hermes must present to THIS server (Hermes -> MCP auth).
MCP_AUTH_TOKEN = os.getenv("MCP_AUTH_TOKEN", "").strip()

# --- Backend (this server -> MOLi REST API) ---------------------------------
BACKEND_BASE_URL = os.getenv("BACKEND_BASE_URL", "http://127.0.0.1:8000").rstrip("/")
MCP_BACKEND_USERNAME = os.getenv("MCP_BACKEND_USERNAME", "hermes")
MCP_BACKEND_PASSWORD = os.getenv("MCP_BACKEND_PASSWORD", "")
BACKEND_TIMEOUT_SECONDS = float(os.getenv("BACKEND_TIMEOUT_SECONDS", "10"))

# --- Per-action rate limits (requests per minute, enforced in rate_limiter) -
RATE_LIMIT_UNLOCK_PER_MINUTE = int(os.getenv("RATE_LIMIT_UNLOCK_PER_MINUTE", "2"))
RATE_LIMIT_SETTINGS_PER_MINUTE = int(os.getenv("RATE_LIMIT_SETTINGS_PER_MINUTE", "5"))
RATE_LIMIT_CRUD_PER_MINUTE = int(os.getenv("RATE_LIMIT_CRUD_PER_MINUTE", "10"))


def detect_tailscale_ip(interface: str = TAILSCALE_INTERFACE) -> Optional[str]:
    """Return the IPv4 address bound to the Tailscale interface, or None."""
    try:
        result = subprocess.run(
            ["ip", "-4", "-o", "addr", "show", "dev", interface],
            capture_output=True, text=True, timeout=5,
        )
    except (FileNotFoundError, subprocess.SubprocessError):
        return None
    if result.returncode != 0:
        return None
    # e.g. "12: tailscale0    inet 100.72.74.25/32 scope global tailscale0"
    for token in result.stdout.split():
        if token.count(".") == 3 and "/" in token:
            return token.split("/", 1)[0]
    return None


def resolve_bind_host() -> str:
    """Decide the bind host: explicit MCP_HOST > detected Tailscale IP.

    Raises RuntimeError if neither is available — we refuse to fall back to
    0.0.0.0 because that would expose door control beyond the Tailscale mesh.
    """
    if MCP_HOST in {"0.0.0.0", "::", "*"}:
        raise RuntimeError(
            f"拒絕不安全的 MCP_HOST={MCP_HOST!r}；請指定 loopback 或私有介面的明確位址"
        )
    if MCP_HOST:
        return MCP_HOST
    detected = detect_tailscale_ip()
    if detected:
        return detected
    raise RuntimeError(
        "無法決定綁定位址：請設定 MCP_HOST=<tailscale-ip>，或確認 "
        f"{TAILSCALE_INTERFACE} 介面存在。拒絕綁定 0.0.0.0 以免門禁暴露於其他網段。"
    )


def validate_config() -> None:
    """Fail fast on missing secrets before the server starts serving."""
    missing = []
    if not MCP_AUTH_TOKEN:
        missing.append("MCP_AUTH_TOKEN（Hermes 連線本服務所需的 bearer token）")
    if not MCP_BACKEND_PASSWORD:
        missing.append("MCP_BACKEND_PASSWORD（後端服務帳號密鑰）")
    if missing:
        raise RuntimeError("缺少必要環境變數：\n  - " + "\n  - ".join(missing))

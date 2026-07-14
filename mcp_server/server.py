"""Hermes MCP server — FastMCP tools over Streamable HTTP.

Exposes MOLi door-control + management as MCP tools. Each tool is a thin wrapper
over the backend REST API (auth handled in backend.py). State-changing tools are
rate-limited (rate_limiter.py); read-only tools are not.

Run (from repo root):  python -m mcp_server.server
"""
import json
import logging
import secrets

import uvicorn
from mcp.server.fastmcp import FastMCP
from mcp.types import ToolAnnotations
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

from mcp_server import config
from mcp_server.backend import backend, BackendError
from mcp_server.rate_limiter import rate_limiter

log = logging.getLogger(__name__)

MCP_INSTRUCTIONS = """MOLi Door controls a physical access-control system.
For every request to read or change door state, actually call the matching tool.
Never claim that a query or change succeeded without a successful tool result.
After changing door settings, require door_set_mode.verified=true before reporting
completion; otherwise clearly report the failed checks or backend error.
"""

mcp = FastMCP(
    "hermes-moli-door",
    instructions=MCP_INSTRUCTIONS,
    stateless_http=True,
    json_response=True,
)

READ_ONLY = ToolAnnotations(
    readOnlyHint=True,
    destructiveHint=False,
    idempotentHint=True,
    openWorldHint=False,
)
WRITE = ToolAnnotations(
    readOnlyHint=False,
    destructiveHint=False,
    idempotentHint=False,
    openWorldHint=False,
)
DESTRUCTIVE = ToolAnnotations(
    readOnlyHint=False,
    destructiveHint=True,
    idempotentHint=False,
    openWorldHint=False,
)


async def _safe(coro) -> dict:
    """Await a backend call, converting failures into a friendly error dict."""
    try:
        result = await coro
    except BackendError as exc:
        return {"error": "backend_error", "detail": str(exc)}
    return result if isinstance(result, dict) else {"result": result}


def _rate_limited(action: str, limit_per_minute: int) -> bool:
    return not rate_limiter.is_allowed(action, limit_per_minute)


# ===================== READ-ONLY TOOLS (no rate limit) =====================

@mcp.tool(annotations=READ_ONLY)
async def door_get_status() -> dict:
    """查詢門禁即時狀態：門鎖狀態(locked/unlocking/held_open)、目前生效模式、
    每週排程階段、GPIO 與讀卡機可用性。唯讀，不會改變任何狀態。"""
    return await _safe(backend.get("/admin/door/status"))


@mcp.tool(annotations=READ_ONLY)
async def door_events(limit: int = 20) -> dict:
    """查詢最近的門禁控制事件（遠端開門、模式變更、排程上鎖等稽核紀錄）。唯讀。"""
    return await _safe(backend.get("/admin/door/events", params={"limit": limit}))


@mcp.tool(annotations=READ_ONLY)
async def list_users() -> dict:
    """列出所有使用者及其卡片數量。唯讀。"""
    return await _safe(backend.get("/admin/users"))


@mcp.tool(annotations=READ_ONLY)
async def get_user_cards(user_id: str) -> dict:
    """查詢指定使用者的所有卡片。唯讀。"""
    return await _safe(backend.get(f"/admin/users/{user_id}/cards"))


@mcp.tool(annotations=READ_ONLY)
async def list_cards() -> dict:
    """列出所有 RFID 卡片及其擁有者。唯讀。"""
    return await _safe(backend.get("/admin/cards"))


@mcp.tool(annotations=READ_ONLY)
async def query_access_logs(limit: int = 50) -> dict:
    """查詢最近的刷卡存取紀錄。唯讀。"""
    return await _safe(backend.get("/admin/logs", params={"limit": limit}))


@mcp.tool(annotations=READ_ONLY)
async def get_stats() -> dict:
    """取得統計數據（使用者/卡片/管理員/紀錄數、當月存取數、當週活躍使用者）。唯讀。"""
    return await _safe(backend.get("/admin/stats"))


# ================= STATE-CHANGING TOOLS (rate limited) =====================

@mcp.tool(annotations=WRITE)
async def door_unlock() -> dict:
    """遠端開門：觸發門鎖開啟（持續 LOCK_DURATION 秒後自動上鎖）。
    會寫入 DoorEvent 稽核並發送 Telegram 通知。受開門速率限制保護。"""
    if _rate_limited("door_unlock", config.RATE_LIMIT_UNLOCK_PER_MINUTE):
        return {"error": "rate_limited",
                "detail": f"開門每分鐘上限 {config.RATE_LIMIT_UNLOCK_PER_MINUTE} 次"}
    return await _safe(backend.post("/admin/door/unlock"))


@mcp.tool(annotations=WRITE)
async def door_set_mode(
    access_mode: str,
    weekday_mode_overrides: dict[str, str | None] | None = None,
    daily_lock_time: str | None = None,
    first_unlock_time: str | None = None,
    apply_timing: str = "immediate",
) -> dict:
    """設定門禁模式與每週排程。

    access_mode: 'normal'(一般計時開門) | 'always_locked'(永遠上鎖) |
      'first_scan_hold'(首刷常開、時段外拒絕) | 'first_scan_flex'(首刷常開、時段外計時開門)
    weekday_mode_overrides: JSON 物件，鍵為 mon..sun，值為模式或 null（沿用預設）。
      若要星期一至日全部沿用 access_mode，請將七天都設為 null。
    daily_lock_time / first_unlock_time: 'HH:MM'，共用時段（first 必須早於 daily）
    apply_timing: 'immediate'(立即生效) | 'next_cycle'(今日上鎖後生效，限常開模式間切換)
    必須以回傳的 verified=true 作為設定完成依據；否則不得宣稱完成。
    """
    if _rate_limited("door_settings", config.RATE_LIMIT_SETTINGS_PER_MINUTE):
        return {"error": "rate_limited",
                "detail": f"模式變更每分鐘上限 {config.RATE_LIMIT_SETTINGS_PER_MINUTE} 次"}
    data: dict[str, str] = {"access_mode": access_mode, "apply_timing": apply_timing}
    if weekday_mode_overrides is not None:
        data["weekday_mode_overrides"] = json.dumps(
            weekday_mode_overrides,
            ensure_ascii=False,
            separators=(",", ":"),
        )
    if daily_lock_time is not None:
        data["daily_lock_time"] = daily_lock_time
    if first_unlock_time is not None:
        data["first_unlock_time"] = first_unlock_time
    result = await _safe(backend.put("/admin/door/settings", data=data))
    if "error" in result:
        return {**result, "verified": False}

    status = await _safe(backend.get("/admin/door/status"))
    if "error" in status:
        return {
            **result,
            "verified": False,
            "verification_error": status,
        }

    checks = {
        "default_access_mode": status.get("default_access_mode") == access_mode,
    }
    if weekday_mode_overrides is not None:
        actual_overrides = status.get("weekday_mode_overrides") or {}
        checks["weekday_mode_overrides"] = all(
            actual_overrides.get(day) == mode
            for day, mode in weekday_mode_overrides.items()
        )
    if daily_lock_time is not None:
        checks["daily_lock_time"] = status.get("schedule_lock_time") == daily_lock_time
    if first_unlock_time is not None:
        checks["first_unlock_time"] = (
            status.get("schedule_first_unlock_time") == first_unlock_time
        )

    return {
        **result,
        "status": status,
        "verified": all(checks.values()),
        "verification_checks": checks,
    }


@mcp.tool(annotations=WRITE)
async def create_user(
    student_id: str,
    name: str,
    email: str | None = None,
    telegram_id: str | None = None,
) -> dict:
    """新增使用者。受 CRUD 速率限制保護。"""
    if _rate_limited("crud", config.RATE_LIMIT_CRUD_PER_MINUTE):
        return {"error": "rate_limited", "detail": f"CRUD 每分鐘上限 {config.RATE_LIMIT_CRUD_PER_MINUTE} 次"}
    data = {"student_id": student_id, "name": name}
    if email is not None:
        data["email"] = email
    if telegram_id is not None:
        data["telegram_id"] = telegram_id
    return await _safe(backend.post("/admin/users", data=data))


@mcp.tool(annotations=WRITE)
async def update_user(
    user_id: str,
    name: str,
    student_id: str,
    email: str | None = None,
    telegram_id: str | None = None,
    is_active: str = "true",
) -> dict:
    """修改使用者資料（name 與 student_id 為必填，沿用既有值請帶回原值）。受 CRUD 速率限制。"""
    if _rate_limited("crud", config.RATE_LIMIT_CRUD_PER_MINUTE):
        return {"error": "rate_limited", "detail": f"CRUD 每分鐘上限 {config.RATE_LIMIT_CRUD_PER_MINUTE} 次"}
    data = {"name": name, "student_id": student_id, "is_active": is_active}
    if email is not None:
        data["email"] = email
    if telegram_id is not None:
        data["telegram_id"] = telegram_id
    return await _safe(backend.put(f"/admin/users/{user_id}", data=data))


@mcp.tool(annotations=DESTRUCTIVE)
async def delete_user(user_id: str) -> dict:
    """刪除使用者及其所有卡片（cascade）。受 CRUD 速率限制保護。"""
    if _rate_limited("crud", config.RATE_LIMIT_CRUD_PER_MINUTE):
        return {"error": "rate_limited", "detail": f"CRUD 每分鐘上限 {config.RATE_LIMIT_CRUD_PER_MINUTE} 次"}
    return await _safe(backend.delete(f"/admin/users/{user_id}"))


@mcp.tool(annotations=WRITE)
async def create_card(
    user_id: str,
    rfid_uid: str,
    nickname: str | None = None,
) -> dict:
    """為指定使用者新增卡片（手動輸入 RFID UID）。
    需要實體刷卡綁定流程時請改用後台網頁。受 CRUD 速率限制保護。"""
    if _rate_limited("crud", config.RATE_LIMIT_CRUD_PER_MINUTE):
        return {"error": "rate_limited", "detail": f"CRUD 每分鐘上限 {config.RATE_LIMIT_CRUD_PER_MINUTE} 次"}
    data = {"user_id": user_id, "rfid_uid": rfid_uid}
    if nickname is not None:
        data["nickname"] = nickname
    return await _safe(backend.post("/admin/cards", data=data))


@mcp.tool(annotations=WRITE)
async def update_card(card_id: str, nickname: str | None = None, is_active: str = "true") -> dict:
    """修改卡片（暱稱、啟用狀態）。受 CRUD 速率限制保護。"""
    if _rate_limited("crud", config.RATE_LIMIT_CRUD_PER_MINUTE):
        return {"error": "rate_limited", "detail": f"CRUD 每分鐘上限 {config.RATE_LIMIT_CRUD_PER_MINUTE} 次"}
    data = {"is_active": is_active}
    if nickname is not None:
        data["nickname"] = nickname
    return await _safe(backend.put(f"/admin/cards/{card_id}", data=data))


@mcp.tool(annotations=DESTRUCTIVE)
async def delete_card(card_id: str) -> dict:
    """刪除（停用並移除）指定卡片。受 CRUD 速率限制保護。"""
    if _rate_limited("crud", config.RATE_LIMIT_CRUD_PER_MINUTE):
        return {"error": "rate_limited", "detail": f"CRUD 每分鐘上限 {config.RATE_LIMIT_CRUD_PER_MINUTE} 次"}
    return await _safe(backend.delete(f"/admin/cards/{card_id}"))


# ============================ HTTP APP + AUTH ==============================

class BearerAuthMiddleware(BaseHTTPMiddleware):
    """Require ``Authorization: Bearer <MCP_AUTH_TOKEN>`` for Hermes → MCP.

    /health is exempt so orchestration can probe readiness without the token.
    """

    def __init__(self, app, token: str):
        super().__init__(app)
        self._token = token

    async def dispatch(self, request: Request, call_next):
        if request.url.path == "/health":
            return await call_next(request)
        scheme, _, presented = request.headers.get("Authorization", "").partition(" ")
        if scheme.lower() != "bearer" or not secrets.compare_digest(presented.strip(), self._token):
            log.warning("MCP auth failed from %s", request.client)
            return JSONResponse({"detail": "Unauthorized"}, status_code=401)
        return await call_next(request)


async def health(_request: Request) -> JSONResponse:
    return JSONResponse({"status": "ok", "service": "hermes-moli-door-mcp"})


def build_app():
    app = mcp.streamable_http_app()
    app.router.routes.insert(0, Route("/health", health, methods=["GET"]))
    app.add_middleware(BearerAuthMiddleware, token=config.MCP_AUTH_TOKEN)
    return app


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="[%(asctime)s] %(name)s - %(levelname)s - %(message)s")
    config.validate_config()
    host = config.resolve_bind_host()
    log.info("🚀 Hermes MCP server on %s:%s  (backend=%s)", host, config.MCP_PORT, config.BACKEND_BASE_URL)
    uvicorn.run(build_app(), host=host, port=config.MCP_PORT, log_level="info")


if __name__ == "__main__":
    main()

"""FastAPI 共用 Dependencies

提供跨路由的共用依賴項，包括身份驗證、權限檢查等。

身份憑證支援兩種來源（**Bearer 優先、Cookie 後備**）：
  - 瀏覽器後台：`admin_token` Cookie（httponly）
  - 程式化呼叫（Hermes MCP / API 自動化）：`Authorization: Bearer <jwt>`
"""
from typing import Optional
from fastapi import Cookie, Header, HTTPException
from app.database import SessionLocal, Admin
from app.services.admin_management import (
    ADMIN_ACCOUNT_TYPES,
    MONITOR_ACCOUNT_TYPES,
    MONITOR_OPEN_ACCOUNT_TYPE,
)
from app.services.auth import verify_access_token
import logging

log = logging.getLogger(__name__)


def _extract_bearer_token(authorization: Optional[str]) -> Optional[str]:
    """從 `Authorization: Bearer <token>` 標頭取出 JWT；格式不符則回 None。"""
    if not authorization:
        return None
    scheme, _, token = authorization.partition(" ")
    if scheme.lower() != "bearer":
        return None
    token = token.strip()
    return token or None


def _select_token(admin_token: Optional[str], authorization: Optional[str]) -> Optional[str]:
    """挑選要驗證的 token：Authorization header (Bearer) 優先，cookie 後備。"""
    return _extract_bearer_token(authorization) or admin_token


def _resolve_admin(admin_token: Optional[str]) -> Optional[dict]:
    """Resolve the current admin from the JWT and database state."""
    if not admin_token:
        return None

    payload = verify_access_token(admin_token)
    if not payload:
        return None

    admin_id = payload.get("id")
    if not admin_id:
        return None

    with SessionLocal() as db:
        admin = db.query(Admin).filter(Admin.id == admin_id).first()
        if not admin:
            return None

        # 即時撤銷：停用的帳號（例如外洩的服務帳號）立即失效，
        # 不必等 token 過期。每個請求都會走這條 DB 查詢，因此成本已內含。
        if not admin.is_enabled:
            log.warning(f"⚠️ Disabled admin attempted access: {admin.username}")
            return None

        return {
            "id": admin.id,
            "username": admin.username,
            "name": admin.name,
            "sub": admin.username,
            "account_type": admin.account_type,
        }


def get_optional_admin(
    admin_token: Optional[str] = Cookie(None, alias="admin_token"),
    authorization: Optional[str] = Header(None),
) -> Optional[dict]:
    """Return the current admin if the token is valid and the admin still exists."""
    admin = _resolve_admin(_select_token(admin_token, authorization))
    if admin and admin["account_type"] not in ADMIN_ACCOUNT_TYPES:
        return None
    return admin


def _authenticate(admin_token: Optional[str], authorization: Optional[str]) -> dict:
    """驗證憑證並回傳帳號資訊，不檢查帳號類型；失敗時拋出 401。"""
    token = _select_token(admin_token, authorization)
    if not token:
        log.warning("⚠️ Unauthorized access attempt: No admin token provided")
        raise HTTPException(status_code=401, detail="未授權：請先登入")

    admin = _resolve_admin(token)
    if not admin:
        log.warning("⚠️ Unauthorized access attempt: Invalid token or admin disabled")
        raise HTTPException(status_code=401, detail="登入已過期或憑證無效")

    return admin


def require_account_types(allowed: frozenset[str]):
    """建立只允許指定帳號類型的 Dependency；類型不符時拋出 403。"""

    def dependency(
        admin_token: Optional[str] = Cookie(None, alias="admin_token"),
        authorization: Optional[str] = Header(None),
    ) -> dict:
        account = _authenticate(admin_token, authorization)
        if account["account_type"] not in allowed:
            log.warning(f"⚠️ Forbidden: {account['username']} (type={account['account_type']})")
            raise HTTPException(status_code=403, detail="此帳號沒有執行這項操作的權限")
        return account

    return dependency


get_monitor = require_account_types(ADMIN_ACCOUNT_TYPES | MONITOR_ACCOUNT_TYPES)
get_monitor_opener = require_account_types(ADMIN_ACCOUNT_TYPES | {MONITOR_OPEN_ACCOUNT_TYPE})


def get_current_admin(
    admin_token: Optional[str] = Cookie(None, alias="admin_token"),
    authorization: Optional[str] = Header(None),
) -> dict:
    """
    驗證管理員身份（Dependency）

    使用方式（建議用 Depends 注入）：
        from fastapi import Depends
        from app.routers.dependencies import get_current_admin

        @router.get("/protected")
        async def protected_endpoint(current_admin: dict = Depends(get_current_admin)):
            return {"message": f"Hello {current_admin['name']}"}

    Args:
        admin_token: 從 `admin_token` Cookie 取得的 JWT（瀏覽器）
        authorization: `Authorization: Bearer <jwt>` 標頭（程式化呼叫）

    Returns:
        dict: 包含管理員資訊的字典
            - id (str): 管理員 UUID
            - username (str): 使用者名稱
            - name (str): 管理員姓名
            - sub (str): JWT subject（等同 username）
            - account_type (str): 'human' 或 'service'

    Raises:
        HTTPException 401: 未提供 token、token 無效、或帳號已停用
        HTTPException 403: 帳號類型不具管理員權限（例如監視系統帳號）
    """
    return _require_admin(admin_token, authorization)


_require_admin = require_account_types(ADMIN_ACCOUNT_TYPES)

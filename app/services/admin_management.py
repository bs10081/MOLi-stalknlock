"""Service-account management for programmatic (Hermes MCP) access.

Service accounts reuse the existing ``admins`` table but are tagged
``account_type='service'``. They authenticate via ``POST /auth/token`` using a
long random secret whose plaintext is shown only once at creation; only the
bcrypt hash is persisted (the same scheme as human passwords).

``account_type='service'`` has the same access as a human admin.
``account_type='service_monitor'`` can only read recent unlock timestamps and
correct the direction of a swipe. ``account_type='service_monitor_open'`` can
additionally unlock the door.

Revocation is instant: set ``is_enabled=False`` and every existing token is
rejected on its next request (``_resolve_admin`` checks the flag per request).
"""
import logging
import secrets
from typing import Tuple

from sqlalchemy.orm import Session

from app.database import Admin, generate_uuid
from app.services.auth import hash_password

log = logging.getLogger(__name__)

HUMAN_ACCOUNT_TYPE = "human"
SERVICE_ACCOUNT_TYPE = "service"
MONITOR_ACCOUNT_TYPE = "service_monitor"
MONITOR_OPEN_ACCOUNT_TYPE = "service_monitor_open"

# 可使用管理員端點的帳號類型；不在此列的一律由 get_current_admin 拒絕
ADMIN_ACCOUNT_TYPES = frozenset({HUMAN_ACCOUNT_TYPE, SERVICE_ACCOUNT_TYPE})
MONITOR_ACCOUNT_TYPES = frozenset({MONITOR_ACCOUNT_TYPE, MONITOR_OPEN_ACCOUNT_TYPE})
SERVICE_ACCOUNT_TYPES = MONITOR_ACCOUNT_TYPES | {SERVICE_ACCOUNT_TYPE}


def create_service_account(
    db: Session,
    username: str,
    name: str = "🤖 Hermes (MCP)",
    account_type: str = SERVICE_ACCOUNT_TYPE,
) -> Tuple[Admin, str]:
    """Create a service account; returns ``(admin_row, plaintext_secret)``.

    The plaintext secret is generated here and returned ONCE — store it in a
    Docker secret / env var, never in git.
    """
    if account_type not in SERVICE_ACCOUNT_TYPES:
        raise ValueError(f"不支援的服務帳號類型：{account_type}")
    if db.query(Admin).filter(Admin.username == username).first():
        raise ValueError(f"帳號 '{username}' 已存在")

    secret = secrets.token_urlsafe(48)
    admin = Admin(
        id=generate_uuid(),
        username=username,
        password_hash=hash_password(secret),
        name=name,
        account_type=account_type,
        is_enabled=True,
    )
    db.add(admin)
    db.commit()
    db.refresh(admin)
    log.info(f"✅ Service account created: {username} (id={admin.id})")
    return admin, secret


def rotate_service_account_secret(db: Session, username: str) -> str:
    """Generate a fresh secret for an existing service account; returns it once."""
    admin = db.query(Admin).filter(Admin.username == username).first()
    if not admin:
        raise ValueError(f"帳號 '{username}' 不存在")
    if admin.account_type not in SERVICE_ACCOUNT_TYPES:
        raise ValueError(f"'{username}' 不是服務帳號，拒絕輪替密鑰")

    secret = secrets.token_urlsafe(48)
    admin.password_hash = hash_password(secret)
    db.commit()
    log.info(f"🔁 Service account secret rotated: {username}")
    return secret


def set_service_account_enabled(db: Session, username: str, enabled: bool) -> None:
    """Enable or disable a service account. Disabling = instant token revocation."""
    admin = db.query(Admin).filter(Admin.username == username).first()
    if not admin:
        raise ValueError(f"帳號 '{username}' 不存在")
    if admin.account_type not in SERVICE_ACCOUNT_TYPES:
        raise ValueError(f"'{username}' 不是服務帳號，拒絕變更啟用狀態")
    admin.is_enabled = enabled
    db.commit()
    log.info(f"{'✅ enabled' if enabled else '⛔ disabled'} service account: {username}")


def set_monitor_unlock_allowed(db: Session, username: str, allowed: bool) -> None:
    """Allow or forbid a monitor account to unlock the door; takes effect on the next request."""
    admin = db.query(Admin).filter(Admin.username == username).first()
    if not admin:
        raise ValueError(f"帳號 '{username}' 不存在")
    if admin.account_type not in MONITOR_ACCOUNT_TYPES:
        raise ValueError(f"'{username}' 不是監視系統帳號，拒絕變更開門權限")
    admin.account_type = MONITOR_OPEN_ACCOUNT_TYPE if allowed else MONITOR_ACCOUNT_TYPE
    db.commit()
    log.info(f"🤖 Service account '{username}' unlock allowed = {allowed}")

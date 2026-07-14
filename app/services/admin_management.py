"""Service-account management for programmatic (Hermes MCP) access.

Service accounts reuse the existing ``admins`` table but are tagged
``account_type='service'``. They authenticate via ``POST /auth/token`` using a
long random secret whose plaintext is shown only once at creation; only the
bcrypt hash is persisted (the same scheme as human passwords).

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

SERVICE_ACCOUNT_TYPE = "service"


def create_service_account(
    db: Session,
    username: str,
    name: str = "🤖 Hermes (MCP)",
) -> Tuple[Admin, str]:
    """Create a service account; returns ``(admin_row, plaintext_secret)``.

    The plaintext secret is generated here and returned ONCE — store it in a
    Docker secret / env var, never in git.
    """
    if db.query(Admin).filter(Admin.username == username).first():
        raise ValueError(f"帳號 '{username}' 已存在")

    secret = secrets.token_urlsafe(48)
    admin = Admin(
        id=generate_uuid(),
        username=username,
        password_hash=hash_password(secret),
        name=name,
        account_type=SERVICE_ACCOUNT_TYPE,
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
    if admin.account_type != SERVICE_ACCOUNT_TYPE:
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
    if admin.account_type != SERVICE_ACCOUNT_TYPE:
        raise ValueError(f"'{username}' 不是服務帳號，拒絕變更啟用狀態")
    admin.is_enabled = enabled
    db.commit()
    log.info(f"{'✅ enabled' if enabled else '⛔ disabled'} service account: {username}")

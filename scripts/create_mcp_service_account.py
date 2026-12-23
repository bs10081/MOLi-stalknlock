#!/usr/bin/env python3
"""Create / rotate / enable / disable service accounts (Hermes MCP, camera monitor).

Run from the repository root:

    python -m scripts.create_mcp_service_account create  --username hermes
    python -m scripts.create_mcp_service_account rotate  --username hermes
    python -m scripts.create_mcp_service_account disable --username hermes
    python -m scripts.create_mcp_service_account enable   --username hermes

Add ``--monitor`` to ``create`` for a camera monitor. It can only read recent
unlock timestamps and report the direction it saw. Unlocking the door is off by
default and can be switched at any time:

    python -m scripts.create_mcp_service_account create       --username monitor --monitor
    python -m scripts.create_mcp_service_account allow-unlock --username monitor
    python -m scripts.create_mcp_service_account deny-unlock  --username monitor

The plaintext secret is printed ONCE on create/rotate. Store it as a Docker
secret or in the MCP server's MCP_BACKEND_PASSWORD env var — never commit it.
"""
import argparse
import sys

from app.database import SessionLocal, init_db
from app.services.admin_management import (
    MONITOR_ACCOUNT_TYPE,
    SERVICE_ACCOUNT_TYPE,
    create_service_account,
    rotate_service_account_secret,
    set_monitor_unlock_allowed,
    set_service_account_enabled,
)


def _print_secret(username: str, secret: str, mcp_hint: bool = True) -> None:
    print("\n" + "=" * 66)
    print("✅ 服務帳號憑證（僅顯示這一次，請立即保存）")
    print("=" * 66)
    print(f"  username : {username}")
    print(f"  secret   : {secret}")
    if mcp_hint:
        print("-" * 66)
        print("  MCP server 端設定（建議用 Docker secret 注入，切勿寫入 git）：")
        print(f"    MCP_BACKEND_USERNAME={username}")
        print(f"    MCP_BACKEND_PASSWORD={secret}")
    print("=" * 66 + "\n")


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="管理服務帳號")
    parser.add_argument("action", choices=["create", "rotate", "enable", "disable", "allow-unlock", "deny-unlock"])
    parser.add_argument("--username", default="hermes", help="服務帳號使用者名稱")
    parser.add_argument("--name", default=None, help="顯示名稱（會出現在稽核紀錄）")
    parser.add_argument("--monitor", action="store_true", help="建立監視系統帳號，只能查詢開鎖時間與回報刷卡方向")
    args = parser.parse_args(argv)
    if args.monitor and args.action != "create":
        parser.error("--monitor 只能搭配 create")

    init_db()
    with SessionLocal() as db:
        try:
            if args.action == "create":
                if args.monitor:
                    account_type, default_name = MONITOR_ACCOUNT_TYPE, "監視系統"
                else:
                    account_type, default_name = SERVICE_ACCOUNT_TYPE, "🤖 Hermes (MCP)"
                _, secret = create_service_account(db, args.username, args.name or default_name, account_type)
                _print_secret(args.username, secret, mcp_hint=account_type == SERVICE_ACCOUNT_TYPE)
            elif args.action == "rotate":
                secret = rotate_service_account_secret(db, args.username)
                _print_secret(args.username, secret)
            elif args.action == "enable":
                set_service_account_enabled(db, args.username, True)
                print(f"✅ 已啟用服務帳號：{args.username}")
            elif args.action == "disable":
                set_service_account_enabled(db, args.username, False)
                print(f"⛔ 已停用服務帳號：{args.username}（所有既有 token 立即失效）")
            else:
                allowed = args.action == "allow-unlock"
                set_monitor_unlock_allowed(db, args.username, allowed)
                print(f"已{'開啟' if allowed else '關閉'}開門權限：{args.username}")
        except ValueError as exc:
            print(f"❌ {exc}", file=sys.stderr)
            return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())

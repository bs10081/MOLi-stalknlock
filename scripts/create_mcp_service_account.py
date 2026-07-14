#!/usr/bin/env python3
"""Create / rotate / enable / disable the Hermes MCP service account.

Run from the repository root:

    python -m scripts.create_mcp_service_account create  --username hermes
    python -m scripts.create_mcp_service_account rotate  --username hermes
    python -m scripts.create_mcp_service_account disable --username hermes
    python -m scripts.create_mcp_service_account enable   --username hermes

The plaintext secret is printed ONCE on create/rotate. Store it as a Docker
secret or in the MCP server's MCP_BACKEND_PASSWORD env var — never commit it.
"""
import argparse
import sys

from app.database import SessionLocal, init_db
from app.services.admin_management import (
    create_service_account,
    rotate_service_account_secret,
    set_service_account_enabled,
)


def _print_secret(username: str, secret: str) -> None:
    print("\n" + "=" * 66)
    print("✅ 服務帳號憑證（僅顯示這一次，請立即保存）")
    print("=" * 66)
    print(f"  username : {username}")
    print(f"  secret   : {secret}")
    print("-" * 66)
    print("  MCP server 端設定（建議用 Docker secret 注入，切勿寫入 git）：")
    print(f"    MCP_BACKEND_USERNAME={username}")
    print(f"    MCP_BACKEND_PASSWORD={secret}")
    print("=" * 66 + "\n")


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="管理 Hermes MCP 服務帳號")
    parser.add_argument("action", choices=["create", "rotate", "enable", "disable"])
    parser.add_argument("--username", default="hermes", help="服務帳號使用者名稱")
    parser.add_argument("--name", default="🤖 Hermes (MCP)", help="顯示名稱（會出現在稽核紀錄）")
    args = parser.parse_args(argv)

    init_db()
    with SessionLocal() as db:
        try:
            if args.action == "create":
                _, secret = create_service_account(db, args.username, args.name)
                _print_secret(args.username, secret)
            elif args.action == "rotate":
                secret = rotate_service_account_secret(db, args.username)
                _print_secret(args.username, secret)
            elif args.action == "enable":
                set_service_account_enabled(db, args.username, True)
                print(f"✅ 已啟用服務帳號：{args.username}")
            elif args.action == "disable":
                set_service_account_enabled(db, args.username, False)
                print(f"⛔ 已停用服務帳號：{args.username}（所有既有 token 立即失效）")
        except ValueError as exc:
            print(f"❌ {exc}", file=sys.stderr)
            return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())

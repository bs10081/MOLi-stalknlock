"""監視系統帳號只能查詢開鎖時間與回報方向，開門權限需另外開啟，其他管理員端點一律 403。"""
import io
import os
import unittest
from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime, timedelta
from unittest.mock import patch

os.environ.setdefault("DEV_MODE", "true")
os.environ.setdefault("RATE_LIMIT_ENABLED", "false")
os.environ.setdefault("JWT_SECRET_KEY", "test-secret-key-at-least-32-characters-long-xx")

from fastapi import FastAPI  # noqa: E402
from fastapi.routing import APIRoute  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import create_engine  # noqa: E402
from sqlalchemy.orm import sessionmaker  # noqa: E402
from sqlalchemy.pool import StaticPool  # noqa: E402

from app.database import AccessLog, Admin, Base, DoorControlSettings, DoorEvent, User, get_db  # noqa: E402
from app.routers import admin, api, web  # noqa: E402
from app.routers.dependencies import get_current_admin  # noqa: E402
from app.services.admin_management import (  # noqa: E402
    MONITOR_ACCOUNT_TYPE,
    MONITOR_OPEN_ACCOUNT_TYPE,
    SERVICE_ACCOUNT_TYPE,
    create_service_account,
    rotate_service_account_secret,
    set_monitor_unlock_allowed,
    set_service_account_enabled,
)
from app.services.auth import create_access_token  # noqa: E402
from app.services.door_mode import MODE_FIRST_SCAN_HOLD, MODE_NORMAL  # noqa: E402
from app.timezone import APP_TIMEZONE, utcnow  # noqa: E402
from scripts import create_mcp_service_account as cli  # noqa: E402

UNLOCKS = "/api/door/recent-unlocks"


class MonitorServiceAccountTests(unittest.TestCase):
    def setUp(self):
        engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        Base.metadata.create_all(bind=engine)
        self.Session = sessionmaker(autocommit=False, autoflush=False, bind=engine)
        for patcher in (patch("app.routers.dependencies.SessionLocal", self.Session),
                        patch.object(web.limiter, "enabled", False)):
            patcher.start()
            self.addCleanup(patcher.stop)

        def override_get_db():
            with self.Session() as db:
                yield db

        self.app = FastAPI()
        for module in (web, admin, api):
            self.app.include_router(module.router)
        self.app.dependency_overrides[get_db] = override_get_db
        self.client = TestClient(self.app)

    def _account(self, account_type: str, username: str = "camera") -> dict:
        with self.Session() as db:
            account, _ = create_service_account(db, username, username, account_type)
            token = create_access_token({"id": account.id})
        return {"Authorization": f"Bearer {token}"}

    def _seed_unlocks(self):
        now = utcnow()
        with self.Session() as db:
            db.add(User(id="u-1", name="王小明", student_id="11223344"))
            db.add(DoorControlSettings(id=1, access_mode=MODE_NORMAL))
            for seconds_ago in (30, 300):
                db.add(AccessLog(user_id="u-1", rfid_uid="DEADBEEF", action="entry",
                                 timestamp=now - timedelta(seconds=seconds_ago)))
            for seconds_ago, action, result in ((15, "remote_unlock", "accepted"),
                                                (5, "remote_unlock", "rejected"),
                                                (4, "settings_updated", "accepted")):
                db.add(DoorEvent(admin_id="a-1", admin_name="管理員甲", action=action, source="door_control_ui",
                                 result=result, created_at=now - timedelta(seconds=seconds_ago)))
            db.commit()

    def test_monitor_account_is_denied_on_every_admin_route(self):
        for account_type in (MONITOR_ACCOUNT_TYPE, MONITOR_OPEN_ACCOUNT_TYPE):
            self._assert_denied_on_admin_routes(self._account(account_type, account_type))

    def _assert_denied_on_admin_routes(self, headers):
        checked = 0
        for route in self.app.routes:
            if not isinstance(route, APIRoute):
                continue
            if get_current_admin not in {d.call for d in route.dependant.dependencies}:
                continue
            path = route.path
            for name in route.param_convertors:
                path = path.replace("{%s}" % name, "x")
            for method in route.methods:
                with self.subTest(method=method, path=path):
                    resp = self.client.request(method, path, headers=headers)
                    self.assertEqual(resp.status_code, 403, resp.text)
                    checked += 1
        self.assertGreater(checked, 20)

    def test_full_service_account_keeps_admin_access(self):
        headers = self._account(SERVICE_ACCOUNT_TYPE)
        self.assertEqual(self.client.get("/admin/users", headers=headers).status_code, 200)
        self.assertEqual(self.client.get(UNLOCKS, headers=headers).status_code, 200)

    def test_unknown_account_type_is_denied(self):
        with self.Session() as db:
            db.add(Admin(id="a-9", username="other", password_hash="x", name="other", account_type="other"))
            db.commit()
        headers = {"Authorization": f"Bearer {create_access_token({'id': 'a-9'})}"}
        for path in ("/me", "/admin/users", UNLOCKS):
            with self.subTest(path=path):
                self.assertEqual(self.client.get(path, headers=headers).status_code, 403)

    def test_unlocks_requires_credentials(self):
        self.assertEqual(self.client.get(UNLOCKS).status_code, 401)
        self.assertEqual(self.client.get(UNLOCKS, headers={"Authorization": "Bearer wrong"}).status_code, 401)

    def test_disabled_monitor_account_is_rejected(self):
        headers = self._account(MONITOR_ACCOUNT_TYPE)
        self.assertEqual(self.client.get(UNLOCKS, headers=headers).status_code, 200)
        with self.Session() as db:
            set_service_account_enabled(db, "camera", False)
        self.assertEqual(self.client.get(UNLOCKS, headers=headers).status_code, 401)

    def test_token_endpoint_uses_service_expiry_and_rotated_secret(self):
        self._account(MONITOR_ACCOUNT_TYPE)
        with self.Session() as db:
            secret = rotate_service_account_secret(db, "camera")
        with patch("app.routers.web.SERVICE_TOKEN_EXPIRE_MINUTES", 7):
            resp = self.client.post("/auth/token", data={"username": "camera", "password": secret})
        self.assertEqual(resp.status_code, 200, resp.text)
        self.assertEqual(resp.json()["expires_in"], 7 * 60)

    def test_unlocks_contains_only_source_and_time(self):
        self._seed_unlocks()
        resp = self.client.get(UNLOCKS, params={"seconds": 120}, headers=self._account(MONITOR_ACCOUNT_TYPE))
        self.assertEqual(resp.status_code, 200, resp.text)
        body = resp.json()
        self.assertFalse(body["door_unlocked"])
        self.assertEqual([u["source"] for u in body["unlocks"]], ["rfid", "remote_unlock"])
        for unlock in body["unlocks"]:
            self.assertEqual(set(unlock), {"id", "source", "at"})
            self.assertIsNotNone(datetime.fromisoformat(unlock["at"]).tzinfo)
        for private in ("王小明", "11223344", "DEADBEEF", "管理員甲", "u-1", "a-1"):
            self.assertNotIn(private, resp.text)

    def test_unlocks_rejects_window_over_limit(self):
        headers = self._account(MONITOR_ACCOUNT_TYPE)
        self.assertEqual(self.client.get(UNLOCKS, params={"seconds": 601}, headers=headers).status_code, 422)

    def test_unlocks_reports_held_open_door(self):
        with self.Session() as db:
            db.add(DoorControlSettings(id=1, access_mode=MODE_FIRST_SCAN_HOLD, first_unlock_time="09:00",
                                       daily_lock_time="22:00", schedule_hold_date="2026-12-16"))
            db.commit()
        headers = self._account(MONITOR_ACCOUNT_TYPE)
        with patch("app.services.door_mode.now_app_timezone",
                   return_value=datetime(2026, 12, 16, 14, 0, tzinfo=APP_TIMEZONE)):
            self.assertTrue(self.client.get(UNLOCKS, headers=headers).json()["door_unlocked"])

    def _unlock(self, headers, **data):
        with patch("app.routers.admin.open_lock") as open_lock, patch("app.routers.admin.send_telegram") as notify:
            return self.client.post("/api/door/unlock", headers=headers, data=data), open_lock, notify

    def test_unlock_is_denied_until_allowed_and_can_be_revoked(self):
        headers = self._account(MONITOR_ACCOUNT_TYPE)
        for allowed, expected in ((None, 403), (True, 200), (False, 403)):
            if allowed is not None:
                with self.Session() as db:
                    set_monitor_unlock_allowed(db, "camera", allowed)
            with self.subTest(allowed=allowed):
                resp, open_lock, _ = self._unlock(headers)
                self.assertEqual(resp.status_code, expected, resp.text)
                self.assertEqual(open_lock.called, expected == 200)

    def test_command_line_creates_and_switches_unlock(self):
        def account_type():
            with self.Session() as db:
                return db.query(Admin).filter(Admin.username == "monitor").one().account_type

        with patch.object(cli, "SessionLocal", self.Session), patch.object(cli, "init_db"), \
                redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            for action, expected in (("create", MONITOR_ACCOUNT_TYPE), ("allow-unlock", MONITOR_OPEN_ACCOUNT_TYPE),
                                     ("deny-unlock", MONITOR_ACCOUNT_TYPE)):
                extra = ["--monitor"] if action == "create" else []
                self.assertEqual(cli.main([action, "--username", "monitor", *extra]), 0)
                self.assertEqual(account_type(), expected)
            self.assertEqual(cli.main(["allow-unlock", "--username", "nobody"]), 1)

    def test_unlock_records_event_with_source_and_reason(self):
        resp, _, notify = self._unlock(self._account(MONITOR_OPEN_ACCOUNT_TYPE), reason="手勢開門")
        self.assertEqual(set(resp.json()), {"message", "lock_duration_seconds"})
        with self.Session() as db:
            event = db.query(DoorEvent).one()
        self.assertEqual((event.action, event.source, event.result), ("remote_unlock", "monitor", "accepted"))
        self.assertIn("手勢開門", event.description)
        self.assertIn("手勢開門", notify.call_args.args[0])

    def test_unlock_rejects_missing_credentials_and_long_reason(self):
        self.assertEqual(self._unlock({})[0].status_code, 401)
        resp, open_lock, _ = self._unlock(self._account(MONITOR_OPEN_ACCOUNT_TYPE), reason="x" * 101)
        self.assertEqual(resp.status_code, 422)
        open_lock.assert_not_called()

    def test_unlock_permission_only_applies_to_monitor_accounts(self):
        self._account(SERVICE_ACCOUNT_TYPE)
        with self.Session() as db, self.assertRaises(ValueError):
            set_monitor_unlock_allowed(db, "camera", True)

    def test_cannot_create_unsupported_account_type(self):
        with self.Session() as db, self.assertRaises(ValueError):
            create_service_account(db, "x", "x", "human")


if __name__ == "__main__":
    unittest.main()

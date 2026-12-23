"""Tests for Bearer-header auth, the /auth/token endpoint, and instant
service-account revocation via the is_enabled flag.

These cover the backend changes that make programmatic (Hermes MCP) access
possible while keeping the existing browser cookie path intact.
"""
import os
import tempfile
import unittest

# Configure an isolated environment BEFORE importing app modules (config.py
# reads env at import time).
os.environ.setdefault("DEV_MODE", "true")
os.environ["RATE_LIMIT_ENABLED"] = "false"
os.environ["JWT_SECRET_KEY"] = "test-secret-key-at-least-32-characters-long-xx"
_db_fd, _DB_PATH = tempfile.mkstemp(suffix=".db")
os.close(_db_fd)
os.environ["DATABASE_URL"] = f"sqlite:///{_DB_PATH}"

from fastapi import FastAPI  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import create_engine  # noqa: E402
from sqlalchemy.orm import sessionmaker  # noqa: E402

import app.database as database  # noqa: E402
import app.routers.dependencies as dependencies  # noqa: E402
from app.database import init_db, Admin  # noqa: E402
from app.services.auth import hash_password  # noqa: E402
from app.routers import web  # noqa: E402

# app.database's engine/SessionLocal bind to whatever DATABASE_URL was set at
# FIRST import, which may not be this module's temp DB if another test module
# imported app.database earlier. Rebind module globals explicitly for isolation
# (including the by-value import in dependencies.py, used by _resolve_admin).
_test_engine = create_engine(f"sqlite:///{_DB_PATH}", connect_args={"check_same_thread": False})
_test_session_factory = sessionmaker(autocommit=False, autoflush=False, bind=_test_engine)
database.engine = _test_engine
SessionLocal = database.SessionLocal = _test_session_factory
dependencies.SessionLocal = _test_session_factory

SERVICE_USERNAME = "hermes"
SERVICE_PASSWORD = "service-account-secret"


class BearerAuthTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        init_db()
        with SessionLocal() as db:
            db.add(Admin(
                username=SERVICE_USERNAME,
                password_hash=hash_password(SERVICE_PASSWORD),
                name="🤖 Hermes (MCP)",
                account_type="service",
                is_enabled=True,
            ))
            db.commit()
        app = FastAPI()
        app.include_router(web.router)
        cls.client = TestClient(app)

    @classmethod
    def tearDownClass(cls):
        try:
            os.remove(_DB_PATH)
        except OSError:
            pass

    def _set_enabled(self, enabled: bool):
        with SessionLocal() as db:
            admin = db.query(Admin).filter(Admin.username == SERVICE_USERNAME).first()
            admin.is_enabled = enabled
            db.commit()

    def _issue_token(self) -> str:
        resp = self.client.post(
            "/auth/token",
            data={"username": SERVICE_USERNAME, "password": SERVICE_PASSWORD},
        )
        self.assertEqual(resp.status_code, 200, resp.text)
        body = resp.json()
        self.assertEqual(body["token_type"], "bearer")
        self.assertGreater(body["expires_in"], 0)
        return body["access_token"]

    def test_token_grants_bearer_access(self):
        token = self._issue_token()
        resp = self.client.get("/me", headers={"Authorization": f"Bearer {token}"})
        self.assertEqual(resp.status_code, 200, resp.text)
        self.assertEqual(resp.json()["account_type"], "service")

    def test_missing_credentials_rejected(self):
        self.client.cookies.clear()
        resp = self.client.get("/me")
        self.assertEqual(resp.status_code, 401)

    def test_anonymous_browser_routes_do_not_crash(self):
        """Optional auth must be resolved by FastAPI, including Header defaults."""
        self.client.cookies.clear()
        for path in ("/", "/login"):
            with self.subTest(path=path):
                resp = self.client.get(path, follow_redirects=False)
                self.assertNotEqual(resp.status_code, 500, resp.text)
                self.assertIn(resp.status_code, (200, 307))

    def test_cookie_path_still_works(self):
        token = self._issue_token()
        resp = self.client.get("/me", headers={"Cookie": f"admin_token={token}"})
        self.assertEqual(resp.status_code, 200, resp.text)

    def test_wrong_password_rejected(self):
        resp = self.client.post(
            "/auth/token",
            data={"username": SERVICE_USERNAME, "password": "wrong"},
        )
        self.assertEqual(resp.status_code, 401)

    def test_disabled_account_revoked_instantly(self):
        token = self._issue_token()
        # Valid while enabled
        ok = self.client.get("/me", headers={"Authorization": f"Bearer {token}"})
        self.assertEqual(ok.status_code, 200)
        # Disable -> same (unexpired) token is rejected on the very next request
        self._set_enabled(False)
        try:
            revoked = self.client.get("/me", headers={"Authorization": f"Bearer {token}"})
            self.assertEqual(revoked.status_code, 401)
            # /auth/token also refuses to mint new tokens for a disabled account
            denied = self.client.post(
                "/auth/token",
                data={"username": SERVICE_USERNAME, "password": SERVICE_PASSWORD},
            )
            self.assertEqual(denied.status_code, 403)
        finally:
            self._set_enabled(True)


if __name__ == "__main__":
    unittest.main()

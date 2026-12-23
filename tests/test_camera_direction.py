"""鏡頭回報方向：改正該筆刷卡、重算同一人之後的推斷，並限制可使用的帳號類型。"""
import asyncio
import os
import unittest
from datetime import datetime, timedelta
from unittest.mock import patch

os.environ.setdefault("DEV_MODE", "true")
os.environ.setdefault("RATE_LIMIT_ENABLED", "false")
os.environ.setdefault("JWT_SECRET_KEY", "test-secret-key-at-least-32-characters-long-xx")

from fastapi import FastAPI  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import create_engine, inspect, text  # noqa: E402
from sqlalchemy.orm import sessionmaker  # noqa: E402
from sqlalchemy.pool import StaticPool  # noqa: E402

import app.database as database  # noqa: E402
import app.main as main  # noqa: E402
from app.database import AccessLog, Base, Card, User, get_db  # noqa: E402
from app.routers import admin, api  # noqa: E402
from app.services.access_tracking import (  # noqa: E402
    DIRECTION_ENTRY,
    DIRECTION_EXIT,
    apply_camera_direction,
    clear_camera_direction,
    count_inferred_occupancy,
    decide_direction,
    get_previous_scans,
)
from app.services.admin_management import (  # noqa: E402
    MONITOR_ACCOUNT_TYPE,
    SERVICE_ACCOUNT_TYPE,
    create_service_account,
)
from app.services.auth import create_access_token  # noqa: E402
from app.timezone import utcnow  # noqa: E402

START = datetime(2026, 12, 22, 1, 0)
IN, OUT = DIRECTION_ENTRY, DIRECTION_EXIT


class CameraDirectionTests(unittest.TestCase):
    def setUp(self):
        engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        Base.metadata.create_all(bind=engine)
        self.Session = sessionmaker(autocommit=False, autoflush=False, bind=engine)
        self.db = self.Session()
        self.addCleanup(self.db.close)

    def _swipes(self, directions, user="u-1", minutes=60, **fields):
        logs = [AccessLog(user_id=user, action="entry", direction=d, timestamp=START + timedelta(minutes=minutes * i),
                          **fields) for i, d in enumerate(directions)]
        self.db.add_all(logs)
        self.db.commit()
        return logs

    def test_correction_flips_every_later_inferred_swipe(self):
        logs = self._swipes([IN, OUT, IN, OUT])
        changed = apply_camera_direction(self.db, logs[1], IN)
        self.assertEqual([log.direction for log in logs], [IN, IN, OUT, IN])
        self.assertEqual(changed, 3)
        self.assertEqual([log.direction_source for log in logs], [None, "camera", None, None])

    def test_next_swipe_continues_from_corrected_direction(self):
        logs = self._swipes([IN, OUT])
        apply_camera_direction(self.db, logs[1], IN)
        self.db.commit()
        now = START + timedelta(hours=5)
        own, other = get_previous_scans(self.db, "u-1", now, 15)
        self.assertEqual(decide_direction(own, other, 1, 15, now=now).direction, OUT)

    def test_recalculation_stops_at_next_confirmed_swipe(self):
        logs = self._swipes([IN, OUT, IN, OUT])
        apply_camera_direction(self.db, logs[2], IN)
        changed = apply_camera_direction(self.db, logs[0], OUT)
        self.assertEqual([log.direction for log in logs], [OUT, IN, IN, OUT])
        self.assertEqual(changed, 2)

    def test_matching_direction_only_marks_source(self):
        logs = self._swipes([IN, OUT])
        self.assertEqual(apply_camera_direction(self.db, logs[0], IN), 0)
        self.assertEqual(logs[0].direction_source, "camera")

    def test_other_users_and_swipes_without_direction_are_untouched(self):
        mine = self._swipes([IN, None, OUT])
        other = self._swipes([IN, OUT], user="u-2")
        apply_camera_direction(self.db, mine[0], OUT)
        self.assertEqual([log.direction for log in mine], [OUT, None, IN])
        self.assertEqual([log.direction for log in other], [IN, OUT])

    def test_same_second_swipes_are_ordered_by_id(self):
        logs = self._swipes([IN, OUT, IN], minutes=0)
        apply_camera_direction(self.db, logs[1], IN)
        self.assertEqual([log.direction for log in logs], [IN, IN, OUT])

    def test_confirmation_clears_conflict_but_keeps_escort_flag(self):
        log = self._swipes([OUT], direction_flags="state_conflict,escort_suspected")[0]
        apply_camera_direction(self.db, log, OUT)
        self.assertEqual(log.direction_flags, "escort_suspected")

    def test_occupancy_uses_each_persons_latest_swipe(self):
        # 三次離開漏刷，鏡頭都確認為進入，最後一次刷卡離開
        logs = self._swipes([IN, OUT, IN, OUT])
        for log in logs[:3]:
            apply_camera_direction(self.db, log, IN)
        apply_camera_direction(self.db, logs[3], OUT)
        self._swipes([OUT], user="u-2")
        self._swipes([OUT, IN], user="u-3")
        self._swipes([IN, None], user="u-4")
        self.db.commit()
        self.assertEqual(count_inferred_occupancy(self.db), 2)

    def test_missed_entry_does_not_flag_other_people(self):
        apply_camera_direction(self.db, self._swipes([IN])[0], OUT)
        self._swipes([IN], user="u-2")
        now = START + timedelta(hours=1)
        own, other = get_previous_scans(self.db, "u-2", now, 15)
        decision = decide_direction(own, other, count_inferred_occupancy(self.db), 15, now=now)
        self.assertEqual((decision.direction, decision.flags), (OUT, ()))

    def test_clearing_restores_inferred_directions(self):
        logs = self._swipes([IN, OUT, IN, OUT])
        apply_camera_direction(self.db, logs[1], IN)
        self.assertEqual(clear_camera_direction(self.db, logs[1], 15), 3)
        self.assertEqual([log.direction for log in logs], [IN, OUT, IN, OUT])
        self.assertIsNone(logs[1].direction_source)
        self.assertEqual(clear_camera_direction(self.db, logs[2], 15), 0)

    def test_clearing_first_swipe_and_double_swipe_flag(self):
        logs = self._swipes([IN, OUT], minutes=0, direction_flags="state_conflict,escort_suspected")
        for log in logs:
            apply_camera_direction(self.db, log, OUT)
        clear_camera_direction(self.db, logs[1], 15)
        self.assertEqual((logs[1].direction, logs[1].direction_flags), (IN, "state_conflict,escort_suspected"))
        clear_camera_direction(self.db, logs[0], 15)
        self.assertEqual([log.direction for log in logs], [IN, OUT])

    def test_double_swipe_reported_twice_keeps_next_swipe_right(self):
        logs = self._swipes([IN, OUT], minutes=0)
        for log in logs:
            apply_camera_direction(self.db, log, IN)
        self.db.commit()
        now = START + timedelta(hours=1)
        own, other = get_previous_scans(self.db, "u-1", now, 15)
        self.assertEqual(decide_direction(own, other, 1, 15, now=now).direction, OUT)

    def test_swipe_is_stored_before_a_waiting_correction_runs(self):
        self.db.add_all([User(id="u-1", student_id="s-1", name="測試"),
                         Card(id="c-1", rfid_uid="uid-1", user_id="u-1")])
        self.db.commit()
        first_id = self._swipes([IN])[0].id

        async def scan_and_correct():
            with self.Session() as scan_db, self.Session() as api_db:
                account = {"username": "admin", "account_type": "human"}
                await asyncio.gather(main.handle_normal_mode("uid-1", scan_db),
                                     api.api_correct_direction(first_id, OUT, account, api_db))
                await asyncio.gather(*(asyncio.all_tasks() - {asyncio.current_task()}))

        with patch.object(main, "open_lock"), patch.object(main, "send_telegram"), \
                patch("app.services.gpio_control.open_lock"):
            asyncio.run(scan_and_correct())
        self.db.expire_all()
        logs = self.db.query(AccessLog).order_by(AccessLog.id)
        self.assertEqual([log.direction for log in logs], [OUT, IN])

    def _client(self):
        patcher = patch("app.routers.dependencies.SessionLocal", self.Session)
        patcher.start()
        self.addCleanup(patcher.stop)

        def override_get_db():
            with self.Session() as db:
                yield db

        app = FastAPI()
        app.include_router(admin.router)
        app.include_router(api.router)
        app.dependency_overrides[get_db] = override_get_db
        return TestClient(app)

    def _headers(self, account_type):
        account, _ = create_service_account(self.db, account_type, account_type, account_type)
        return {"Authorization": f"Bearer {create_access_token({'id': account.id})}"}

    def test_endpoint_permissions(self):
        log_id = self._recent_swipe()
        client = self._client()
        url = f"/api/door/unlocks/{log_id}/direction"
        self.assertEqual(client.put(url, data={"direction": IN}).status_code, 401)
        for account_type, expected in ((MONITOR_ACCOUNT_TYPE, 200), (SERVICE_ACCOUNT_TYPE, 200)):
            with self.subTest(account_type=account_type):
                resp = client.put(url, data={"direction": IN}, headers=self._headers(account_type))
                self.assertEqual(resp.status_code, expected, resp.text)
        self.db.expire_all()
        self.assertEqual(self.db.get(AccessLog, log_id).direction, IN)

    def _recent_swipe(self, seconds=60):
        log = AccessLog(user_id="u-1", action="entry", direction=OUT, timestamp=utcnow() - timedelta(seconds=seconds))
        self.db.add(log)
        self.db.commit()
        return log.id

    def test_monitor_only_corrects_recent_swipes(self):
        client, log_id = self._client(), self._recent_swipe(seconds=700)
        url = f"/api/door/unlocks/{log_id}/direction"
        monitor, admin_like = self._headers(MONITOR_ACCOUNT_TYPE), self._headers(SERVICE_ACCOUNT_TYPE)
        for direction in (IN, "auto"):
            with self.subTest(direction=direction):
                too_old = client.put(url, data={"direction": direction}, headers=monitor)
                missing = client.put("/api/door/unlocks/999/direction", data={"direction": direction}, headers=monitor)
                self.assertEqual((too_old.status_code, too_old.json()), (missing.status_code, missing.json()))
                self.assertEqual(too_old.status_code, 404)
        self.assertEqual(client.put(url, data={"direction": IN}, headers=admin_like).status_code, 200)

    def test_endpoint_clears_confirmation(self):
        url = f"/api/door/unlocks/{self._recent_swipe()}/direction"
        client, headers = self._client(), self._headers(MONITOR_ACCOUNT_TYPE)
        client.put(url, data={"direction": OUT}, headers=headers)
        resp = client.put(url, data={"direction": "auto"}, headers=headers)
        self.assertEqual((resp.status_code, resp.json()["direction"]), (200, IN))

    def test_camera_account_has_no_admin_access(self):
        client, headers = self._client(), self._headers(MONITOR_ACCOUNT_TYPE)
        self.assertEqual(client.get("/api/door/recent-unlocks", headers=headers).status_code, 200)
        self.assertEqual(client.get("/admin/logs", headers=headers).status_code, 403)
        self.assertEqual(client.post("/admin/door/unlock", headers=headers).status_code, 403)

    def test_endpoint_rejects_bad_input(self):
        log_id = self._swipes([OUT])[0].id
        client, headers = self._client(), self._headers(MONITOR_ACCOUNT_TYPE)
        self.assertEqual(client.put(f"/api/door/unlocks/{log_id}/direction", data={"direction": "in"},
                                    headers=headers).status_code, 422)
        self.assertEqual(client.put("/api/door/unlocks/999/direction", data={"direction": IN},
                                    headers=headers).status_code, 404)

    def test_existing_database_gains_direction_source(self):
        engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        with engine.begin() as connection:
            connection.execute(text("CREATE TABLE access_logs (id INTEGER PRIMARY KEY, user_id VARCHAR(36), "
                                    "direction VARCHAR(10), direction_flags VARCHAR(50), timestamp TIMESTAMP)"))
            connection.execute(text("INSERT INTO access_logs (user_id, direction) VALUES ('u-1', 'entry')"))
        with patch.object(database, "engine", engine):
            database._ensure_runtime_columns()
            database._ensure_runtime_columns()
        self.assertIn("direction_source", {c["name"] for c in inspect(engine).get_columns("access_logs")})
        with engine.connect() as connection:
            self.assertEqual(connection.execute(text("SELECT direction, direction_source FROM access_logs")).one(),
                             ("entry", None))


if __name__ == "__main__":
    unittest.main()

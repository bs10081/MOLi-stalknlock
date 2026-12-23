"""單讀卡機下的進出方向推斷與代開標記。

硬體只有一台讀卡機，無法物理判定方向。這裡以「同一使用者刷卡方向交替」
做最佳努力推斷：上次為進入→本次推為離開；無歷史或上次為離開→推為進入。
兩種訊號會標記方向可信度問題：
- escort_suspected：其他使用者在門開窗（window）內接連刷卡 → 可能是代開/同行通行。
- state_conflict：交替假設被打破（本人 window 內連刷）或推論占用人數為 0 時卻出現
  離開（代表有人沒刷卡就進去了，即被代開放行）。
鏡頭看到實際方向時，apply_camera_direction 會改正該筆，並重算同一人之後的推斷，
避免漏刷一次後方向一路相反；clear_camera_direction 可取消確認，恢復成推斷值。
所有函式接受注入 now（naive UTC，對應 SQLite 儲存），便於測試。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Optional

from sqlalchemy import and_, func, or_, select
from sqlalchemy.orm import Session

from app.database import AccessLog
from app.timezone import utcnow

DIRECTION_ENTRY = "entry"
DIRECTION_EXIT = "exit"

FLAG_ESCORT_SUSPECTED = "escort_suspected"
FLAG_STATE_CONFLICT = "state_conflict"

DIRECTION_SOURCE_CAMERA = "camera"

DIRECTION_LABELS = {DIRECTION_ENTRY: "進入", DIRECTION_EXIT: "離開"}
FLAG_LABELS = {FLAG_ESCORT_SUSPECTED: "疑似代開", FLAG_STATE_CONFLICT: "狀態衝突"}


@dataclass(frozen=True)
class PreviousScan:
    direction: str
    timestamp: datetime


@dataclass(frozen=True)
class DirectionDecision:
    direction: str
    flags: tuple[str, ...]

    @property
    def flags_csv(self) -> Optional[str]:
        return ",".join(self.flags) if self.flags else None


def decide_direction(
    previous_own: Optional[PreviousScan],
    previous_other: Optional[PreviousScan],
    inferred_occupancy: int,
    window_seconds: int,
    now: Optional[datetime] = None,
) -> DirectionDecision:
    """依交替假設推斷方向，並標記兩類可信度訊號（純函數）。"""
    now = now or utcnow()
    direction = (
        DIRECTION_EXIT
        if previous_own is not None and previous_own.direction == DIRECTION_ENTRY
        else DIRECTION_ENTRY
    )

    flags: list[str] = []
    window = timedelta(seconds=window_seconds)

    if previous_own is not None and now - previous_own.timestamp <= window:
        # 同一人在門開窗內再次刷卡 → 前一次或本次並非實際通行（例如只是開門讓外面的人）
        flags.append(FLAG_STATE_CONFLICT)
    elif direction == DIRECTION_EXIT and inferred_occupancy <= 0:
        # 系統認為室內沒人卻有人要離開 → 之前有人沒刷卡進去（被代開放行）
        flags.append(FLAG_STATE_CONFLICT)

    if previous_other is not None and now - previous_other.timestamp <= window:
        # 其他人的刷卡仍在門開窗內 → 這次可能是代開或共享同一次開門
        flags.append(FLAG_ESCORT_SUSPECTED)

    return DirectionDecision(direction=direction, flags=tuple(flags))


def get_previous_scans(
    db: Session,
    user_id: str,
    now: datetime,
    window_seconds: int,
) -> tuple[Optional[PreviousScan], Optional[PreviousScan]]:
    """取得本人最後一次有方向的刷卡，與 window 內其他使用者的最後一次。"""
    own = (
        db.query(AccessLog.direction, AccessLog.timestamp)
        .filter(AccessLog.user_id == user_id, AccessLog.direction.isnot(None))
        .order_by(AccessLog.timestamp.desc(), AccessLog.id.desc())
        .first()
    )
    other = (
        db.query(AccessLog.direction, AccessLog.timestamp)
        .filter(
            AccessLog.user_id != user_id,
            AccessLog.direction.isnot(None),
            AccessLog.timestamp >= now - timedelta(seconds=window_seconds),
        )
        .order_by(AccessLog.timestamp.desc(), AccessLog.id.desc())
        .first()
    )
    own_scan = PreviousScan(direction=own[0], timestamp=own[1]) if own else None
    other_scan = PreviousScan(direction=other[0], timestamp=other[1]) if other else None
    return own_scan, other_scan


def count_inferred_occupancy(db: Session) -> int:
    """推論目前在室內的人數：每人最後一筆有方向的紀錄為進入才計入。

    不用進出總數相減，因為鏡頭改正後同一人可能連續兩筆同方向，相減的誤差會一直累積。
    """
    newest_first = (AccessLog.timestamp.desc(), AccessLog.id.desc())
    ranked = (
        select(
            AccessLog.direction,
            func.row_number().over(partition_by=AccessLog.user_id, order_by=newest_first).label("rank"),
        )
        .where(AccessLog.direction.isnot(None))
        .subquery()
    )
    query = select(func.count()).select_from(ranked)
    return db.execute(query.where(ranked.c.rank == 1, ranked.c.direction == DIRECTION_ENTRY)).scalar_one()


def _opposite(direction: str) -> str:
    return DIRECTION_EXIT if direction == DIRECTION_ENTRY else DIRECTION_ENTRY


def apply_camera_direction(db: Session, access_log: AccessLog, direction: str) -> int:
    """以鏡頭看到的方向改正一筆刷卡，並重算同一人之後的推斷；回傳方向有變動的筆數。

    重算到下一筆鏡頭確認過的紀錄為止，沒有方向的歷史紀錄不動。呼叫端負責 commit。
    """
    if direction not in DIRECTION_LABELS:
        raise ValueError(f"不支援的方向：{direction}")

    changed = int(access_log.direction != direction)
    access_log.direction = direction
    access_log.direction_source = DIRECTION_SOURCE_CAMERA
    # 方向已確認，不再是交替假設的矛盾；疑似代開仍保留
    flags = [f for f in (access_log.direction_flags or "").split(",") if f and f != FLAG_STATE_CONFLICT]
    access_log.direction_flags = ",".join(flags) or None
    return changed + _reinfer_later(db, access_log)


def clear_camera_direction(db: Session, access_log: AccessLog, window_seconds: int) -> int:
    """取消鏡頭確認，由同一人的前一筆重新推斷；回傳方向有變動的筆數。呼叫端負責 commit。"""
    if access_log.direction_source != DIRECTION_SOURCE_CAMERA:
        return 0

    previous = (
        db.query(AccessLog)
        .filter(
            AccessLog.user_id == access_log.user_id,
            AccessLog.direction.isnot(None),
            or_(
                AccessLog.timestamp < access_log.timestamp,
                and_(AccessLog.timestamp == access_log.timestamp, AccessLog.id < access_log.id),
            ),
        )
        .order_by(AccessLog.timestamp.desc(), AccessLog.id.desc())
        .first()
    )
    direction = _opposite(previous.direction) if previous else DIRECTION_ENTRY
    changed = int(access_log.direction != direction)
    access_log.direction = direction
    access_log.direction_source = None
    if previous and access_log.timestamp - previous.timestamp <= timedelta(seconds=window_seconds):
        # 還原確認時清掉的連刷旗標
        flags = [FLAG_STATE_CONFLICT, *(access_log.direction_flags or "").split(",")]
        access_log.direction_flags = ",".join(dict.fromkeys(f for f in flags if f))
    return changed + _reinfer_later(db, access_log)


def _reinfer_later(db: Session, access_log: AccessLog) -> int:
    """從指定紀錄起重算同一人之後的推斷，到下一筆鏡頭確認過的紀錄為止。"""
    direction = access_log.direction
    changed = 0
    later_logs = (
        db.query(AccessLog)
        .filter(
            AccessLog.user_id == access_log.user_id,
            AccessLog.direction.isnot(None),
            or_(
                AccessLog.timestamp > access_log.timestamp,
                and_(AccessLog.timestamp == access_log.timestamp, AccessLog.id > access_log.id),
            ),
        )
        .order_by(AccessLog.timestamp.asc(), AccessLog.id.asc())
    )
    for later in later_logs:
        if later.direction_source == DIRECTION_SOURCE_CAMERA:
            break
        direction = _opposite(direction)
        changed += int(later.direction != direction)
        later.direction = direction
    return changed

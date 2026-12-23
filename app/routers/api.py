from datetime import timedelta

from fastapi import APIRouter, BackgroundTasks, Request, Depends, HTTPException, Form, Query
from fastapi.responses import JSONResponse
from sqlalchemy.orm import Session
import logging

from app.database import get_db, Card, AccessLog, DoorControlSettings, DoorEvent
from app.routers.admin import request_remote_unlock
from app.routers.dependencies import get_current_admin, get_monitor, get_monitor_opener
from app.services.access_tracking import DIRECTION_LABELS, apply_camera_direction, clear_camera_direction
from app.services.admin_management import MONITOR_ACCOUNT_TYPES
from app.services.door_mode import SCHEDULE_PHASE_HELD_OPEN, evaluate_schedule
from app.services.telegram import send_telegram
from app.services.rfid_reader import rfid_reader
from app.config import ACCESS_TRACKING_WINDOW_SECONDS, DEV_MODE
from app.timezone import serialize_datetime, utcnow
from app.versioning import get_build_info

log = logging.getLogger(__name__)
router = APIRouter(prefix="/api", tags=["api"])

# 監視系統帳號可查詢與改正的刷卡範圍（秒）
MONITOR_LOOKBACK_SECONDS = 600
DIRECTION_AUTO = "auto"


@router.get("/version")
async def api_version():
    """Return the runtime application version and build metadata."""
    return get_build_info()


@router.get("/door/recent-unlocks")
async def api_recent_unlocks(
    seconds: int = Query(default=120, ge=1, le=MONITOR_LOOKBACK_SECONDS, description="查詢最近幾秒內的開鎖紀錄"),
    _: dict = Depends(get_monitor),
    db: Session = Depends(get_db),
):
    """回傳門是否常開，以及最近 N 秒內刷卡通過與遠端開鎖的時間。

    刷卡另附紀錄 id，供回報方向使用；遠端開鎖的 id 為 None。
    不含姓名、學號、卡號與管理員名稱；不寫入資料庫，也不操作門鎖。
    """
    cutoff = utcnow() - timedelta(seconds=seconds)
    settings = db.query(DoorControlSettings).filter(DoorControlSettings.id == 1).first()

    swipes = db.query(AccessLog.timestamp, AccessLog.id).filter(
        AccessLog.action == "entry", AccessLog.timestamp >= cutoff
    )
    remote_unlocks = db.query(DoorEvent.created_at).filter(
        DoorEvent.action == "remote_unlock",
        DoorEvent.result == "accepted",
        DoorEvent.created_at >= cutoff,
    )
    unlocks = [(at, "rfid", log_id) for at, log_id in swipes]
    unlocks += [(at, "remote_unlock", None) for (at,) in remote_unlocks]
    unlocks.sort(key=lambda unlock: unlock[0])

    return {
        "door_unlocked": settings is not None
        and evaluate_schedule(settings).phase == SCHEDULE_PHASE_HELD_OPEN,
        "window_seconds": seconds,
        "unlocks": [
            {"id": log_id, "source": source, "at": serialize_datetime(at)} for at, source, log_id in unlocks
        ],
    }


@router.put("/door/unlocks/{log_id}/direction")
async def api_correct_direction(
    log_id: int,
    direction: str = Form(..., description="鏡頭看到的方向：entry 或 exit；auto 取消確認"),
    account: dict = Depends(get_monitor),
    db: Session = Depends(get_db),
):
    """以鏡頭看到的方向改正一筆刷卡，並重算同一人之後的推斷方向。

    auto 會取消先前的確認，恢復成推斷值。監視系統帳號只能改最近的紀錄，管理員不受限。
    """
    if direction != DIRECTION_AUTO and direction not in DIRECTION_LABELS:
        raise HTTPException(422, "direction 需為 entry、exit 或 auto")
    access_log = db.query(AccessLog).filter(AccessLog.id == log_id, AccessLog.action == "entry").first()
    cutoff = utcnow() - timedelta(seconds=MONITOR_LOOKBACK_SECONDS)
    is_monitor = account["account_type"] in MONITOR_ACCOUNT_TYPES
    # 超出範圍與不存在的回應相同，避免監視系統帳號探測歷史紀錄
    if access_log is None or (is_monitor and access_log.timestamp < cutoff):
        raise HTTPException(404, "刷卡紀錄不存在或不在可改正的範圍內")

    if direction == DIRECTION_AUTO:
        changed = clear_camera_direction(db, access_log, ACCESS_TRACKING_WINDOW_SECONDS)
    else:
        changed = apply_camera_direction(db, access_log, direction)
    db.commit()
    log.info(f"🧭 {account['username']} set access log {log_id} to {direction} ({changed} changed)")
    return {"id": log_id, "direction": access_log.direction, "changed": changed}


@router.post("/door/unlock")
async def api_unlock_door(
    background_tasks: BackgroundTasks,
    reason: str = Form("", max_length=100, description="開門原因，附在事件說明與通知"),
    account: dict = Depends(get_monitor_opener),
    db: Session = Depends(get_db),
):
    """由監視系統觸發遠端開門；事件來源記為 monitor。"""
    result = await request_remote_unlock(db, background_tasks, account, source="monitor", reason=reason.strip())
    return {key: result[key] for key in ("message", "lock_duration_seconds")}


@router.post("/scan")
async def api_scan(
    request: Request,
    current_admin: dict = Depends(get_current_admin),
    db: Session = Depends(get_db)
):
    """Handle RFID scan for access control (僅限管理員測試)

    **需要管理員權限**
    **僅在開發模式啟用**
    """
    # 僅在開發模式啟用
    if not DEV_MODE:
        raise HTTPException(403, "此端點僅在開發模式可用")

    data = await request.json()
    rfid_uid = data.get("rfid_uid")

    if not rfid_uid:
        return JSONResponse({"error": "missing rfid_uid"}, status_code=400)

    # 檢查卡片是否已註冊（使用新的一對多架構）
    card = db.query(Card).filter(Card.rfid_uid == rfid_uid).first()

    if card and card.user:
        user = card.user
        log.info(f"✅ Access granted (via API scan by {current_admin['name']}): {user.name} ({user.student_id})")

        # Log access
        db.add(AccessLog(
            user_id=user.id,
            card_id=card.id,
            rfid_uid=rfid_uid,
            action="entry"
        ))
        db.commit()

        # Send notification
        send_telegram(f"歡迎！{user.name} ({user.student_id}) 解鎖門禁（測試模式 - {current_admin['name']}）")

        return {
            "status": "allow",
            "user_id": user.id,
            "student_id": user.student_id,
            "name": user.name
        }
    else:
        log.warning(f"⚠️ Unknown card: {rfid_uid} (API scan by {current_admin['name']})")
        return {"status": "deny"}

@router.post("/register/start")
async def api_register_start_deprecated(request: Request):
    """
    **DEPRECATED**: 此端點已廢棄

    請改用：
    - 前端：`POST /register` (web.py)
    - 內部：`POST /mode/register` (main.py)

    Raises:
        HTTPException 410: Gone（端點已移除）
    """
    log.warning("⚠️ Deprecated endpoint called: POST /api/register/start")
    raise HTTPException(
        status_code=410,
        detail="此端點已廢棄，請使用 POST /register 或 POST /mode/register"
    )

@router.post("/register/scan")
async def api_register_scan_deprecated(request: Request):
    """
    **DEPRECATED**: 此端點已廢棄

    綁定流程已整合到主註冊流程中。

    Raises:
        HTTPException 410: Gone（端點已移除）
    """
    log.warning("⚠️ Deprecated endpoint called: POST /api/register/scan")
    raise HTTPException(
        status_code=410,
        detail="此端點已廢棄，綁定功能已整合到主註冊流程"
    )

    return JSONResponse({"error": "invalid_state"}, status_code=400)

# ========== Development Mode API ==========

@router.post("/dev/simulate-scan")
async def simulate_rfid_scan(card_uid: str = Form(...)):
    """
    [開發模式] 模擬 RFID 刷卡
    - 用於本地開發測試，無需實際讀卡機
    - 生產環境應禁用此端點
    """
    if not DEV_MODE:
        raise HTTPException(403, "此端點僅在開發模式可用")

    if not rfid_reader.dev_mode:
        raise HTTPException(403, "RFID 讀卡機不在開發模式")

    try:
        success = await rfid_reader.simulate_scan(card_uid)
        if success:
            return {"status": "ok", "message": f"已模擬刷卡: {card_uid}"}
        else:
            return JSONResponse(
                {"status": "error", "message": "RFID 讀卡機未就緒"},
                status_code=500
            )
    except Exception as e:
        log.error(f"模擬刷卡失敗: {e}")
        raise HTTPException(500, f"模擬刷卡失敗: {str(e)}")

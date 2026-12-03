from fastapi import APIRouter, WebSocket, WebSocketDisconnect
from pydantic import BaseModel
from typing import List, Optional
from datetime import datetime, timezone, timedelta
import asyncio

BANGKOK = timezone(timedelta(hours=7))

router = APIRouter()

# In-memory store (mirrors GAS PropertiesService)
# closed_fleets = ลูกค้าที่ปิดรับจอง (hr-service ตั้งรายลูกค้า) — ปิดแม้อยู่ในช่วงเวลาหรือ override
_schedule = {
    "override": False,
    "start": "",
    "end": "",
    "closed_fleets": [],
}


class ConnectionManager:
    def __init__(self):
        self.active: List[WebSocket] = []

    async def connect(self, ws: WebSocket):
        await ws.accept()
        self.active.append(ws)

    def disconnect(self, ws: WebSocket):
        if ws in self.active:
            self.active.remove(ws)

    async def broadcast(self):
        """ส่ง status ให้ทุก client — คิดแยกตาม fleet ที่ client ส่งมาตอนต่อ (?fleet=)"""
        async def _send(ws: WebSocket):
            try:
                await ws.send_json(compute_status(_ws_fleet(ws)))
            except Exception:
                self.disconnect(ws)

        await asyncio.gather(*[_send(ws) for ws in list(self.active)])


def _ws_fleet(ws: WebSocket) -> Optional[str]:
    return ws.query_params.get("fleet") or None


manager = ConnectionManager()


def compute_status(fleet: Optional[str] = None) -> dict:
    """คำนวณ system status เหมือน getSystemStatus() ใน GAS · ส่ง fleet = เช็คว่าลูกค้านี้ถูกปิดไหม"""
    override = _schedule["override"]
    start = _schedule["start"]
    end = _schedule["end"]
    is_open = False
    fleet_closed = bool(fleet) and fleet in _schedule["closed_fleets"]

    if fleet_closed:
        # แอปเปิดเมื่อ isOpen หรือ override → ต้องเป็น False ทั้งคู่
        override = False
    elif override:
        is_open = True
    elif start and end:
        try:
            now = datetime.now(BANGKOK)
            s = datetime.fromisoformat(start)
            e = datetime.fromisoformat(end)
            # ถ้า naive (ไม่มี timezone) → ถือว่าเป็น Bangkok time
            if s.tzinfo is None:
                s = s.replace(tzinfo=BANGKOK)
            if e.tzinfo is None:
                e = e.replace(tzinfo=BANGKOK)
            is_open = s <= now <= e
        except (ValueError, TypeError):
            is_open = False

    return {
        "isOpen": is_open,
        "override": override,
        "start": start,
        "end": end,
        "fleet": fleet,
        "fleetClosed": fleet_closed,
        "checkedAt": datetime.now(timezone.utc).isoformat()
    }


async def periodic_broadcast():
    """Broadcast status ทุก 60 วินาที เพื่อ sync isOpen เมื่อถึงเวลา start/end"""
    while True:
        await asyncio.sleep(60)
        await manager.broadcast()


# ── Pydantic Models ──────────────────────────────────────────────────────────

class ScheduleIn(BaseModel):
    override: bool
    start: str = ""
    end: str = ""
    # None = ไม่แตะรายการเดิม (GAS เดิมไม่ส่งช่องนี้)
    closed_fleets: Optional[List[str]] = None


class OverrideIn(BaseModel):
    override: bool


# ── REST Endpoints ───────────────────────────────────────────────────────────

@router.get("/system-status")
async def get_system_status(fleet: Optional[str] = None):
    """ดึง status ปัจจุบัน (output เหมือน getSystemStatus() ใน GAS) · ?fleet= = สถานะของลูกค้านั้น"""
    return compute_status(fleet)


@router.get("/system-schedule")
async def get_system_schedule():
    """ดึก raw schedule settings"""
    return {**_schedule, "closed_fleets": list(_schedule["closed_fleets"])}


@router.post("/system-schedule")
async def post_system_schedule(payload: ScheduleIn):
    """อัปเดต schedule → broadcast ไปทุก WebSocket client"""
    _schedule["override"] = payload.override
    _schedule["start"] = payload.start
    _schedule["end"] = payload.end
    if payload.closed_fleets is not None:
        _schedule["closed_fleets"] = sorted({f.strip() for f in payload.closed_fleets if f.strip()})
    status = compute_status()
    await manager.broadcast()
    return {"success": True, "status": status}


@router.put("/system-schedule/override")
async def toggle_override(payload: OverrideIn):
    """เปิด/ปิดระบบทันทีโดยไม่ต้องกำหนด start/end"""
    _schedule["override"] = payload.override
    status = compute_status()
    await manager.broadcast()
    return {"success": True, "status": status}


# ── WebSocket ────────────────────────────────────────────────────────────────

PING_INTERVAL = 25  # วินาที — ต่ำกว่า Render load balancer timeout (~55s)

@router.websocket("/ws/system-status")
async def ws_system_status(ws: WebSocket):
    await manager.connect(ws)
    fleet = _ws_fleet(ws)
    try:
        await ws.send_json(compute_status(fleet))
        while True:
            try:
                # รอ message จาก client ไม่เกิน PING_INTERVAL วินาที
                text = await asyncio.wait_for(ws.receive_text(), timeout=PING_INTERVAL)
                if text == "get-status":
                    await ws.send_json(compute_status(fleet))
            except asyncio.TimeoutError:
                # ไม่มี traffic → ส่ง ping เพื่อ keep-alive
                await ws.send_json({"type": "ping"})
    except WebSocketDisconnect:
        manager.disconnect(ws)
    except Exception:
        manager.disconnect(ws)

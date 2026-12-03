from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from database import get_db
from models.master_model import MasterDriver
from .plant import remap_plant_code

router = APIRouter(prefix="/sbp")

# ======================================================
# 🏭 สระบุรี + บางปะกง — fleet ที่ "ไม่มีแพล้นท์"
# - ลูกค้ากลุ่มนี้ไม่มีโควต้าแพล้นท์ ใช้แค่โควต้ารวมของ fleet ต่อวัน
# - booking / daily quota เก็บ plant = NO_PLANT แถวเดียวต่อวัน
#   (quota ของแถวนั้น = daily_quota ของ fleet) จึงไม่ต้องแก้ตรรกะโควต้าเดิม
# - fleet ของ พจส. หาจาก masterdrivers.client_name (site สสบ./ศบก.)
# - fleet ลาดกระบังไม่อยู่ในชุดนี้ → ทำงานแบบเดิมทุกอย่าง
# ======================================================
NO_PLANT = "ALL"

SBP_SITE_IDS = (3, 6)  # สสบ. (Saraburi), ศบก. (Bang Pakong)

# fleet -> คำในชื่อลูกค้า (เทียบหลังตัดช่องว่างทั้งหมด รวม NBSP)
SBP_FLEETS: dict[str, tuple[str, ...]] = {
    "SCCO": ("ปูนซีเมนต์นครหลวง",),
    "TDM": ("ทีดีเอ็มลอจิสติกส์",),
    "Feedmill": ("เบทาโกร", "ไทยฟู้ดส์สไวน"),
    "ColdChain": ("ดีเอชแอล", "คูห์เน่"),
}


def is_no_plant_fleet(fleet: str | None) -> bool:
    return fleet in SBP_FLEETS


def leave_plant(fleet: str | None, plant: str | None) -> str | None:
    """plant ที่ใช้ในระบบลา — fleet ไม่มีแพล้นท์ได้ NO_PLANT เสมอ (ไม่สนค่าที่ส่งมา)"""
    if is_no_plant_fleet(fleet):
        return NO_PLANT
    return remap_plant_code(plant)


def _squash(s: str | None) -> str:
    return "".join((s or "").split())


def sbp_fleet_of(site_id: int | None, client_name: str | None) -> str | None:
    if site_id not in SBP_SITE_IDS:
        return None
    name = _squash(client_name)
    if not name:
        return None
    for fleet, keys in SBP_FLEETS.items():
        if any(k in name for k in keys):
            return fleet
    return None


# ======================================================
# 📋 fleet สระบุรี+บางปะกง พร้อมจำนวน พจส. (ใช้ตั้งโควต้า)
# ======================================================
@router.get("/fleets")
def list_sbp_fleets(db: Session = Depends(get_db)):
    rows = db.query(MasterDriver.site_id, MasterDriver.client_name).filter(
        MasterDriver.site_id.in_(SBP_SITE_IDS)
    ).all()

    counts = {f: 0 for f in SBP_FLEETS}
    for r in rows:
        fleet = sbp_fleet_of(r.site_id, r.client_name)
        if fleet:
            counts[fleet] += 1

    return {
        "status": "success",
        "data": [
            {"fleet": f, "total_driver": n, "no_plant": True}
            for f, n in counts.items()
        ],
    }

from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session
from datetime import date
import calendar as pycal
from collections import defaultdict

from database import get_db
from models.leave_booking.daily_quota import LeaveDailyQuota
from models.leave_booking.monthly_quota import MonthlyLeaveQuota
from models.leave_booking.booking import DriverLeaveBooking
from models.master_model import MasterDriver
from models.master.plant import PlantMaster
from .plant import remap_plant_code
from .sbp import leave_plant

router = APIRouter(prefix="/calendar")


@router.get("")
def get_calendar(
    year: int,
    month: int,

    # optional filters
    fleet: str | None = Query(default=None),
    plant: str | None = Query(default=None),

    # optional: ถ้าส่งมา จะแสดง driver_booking ของคนนั้น
    driver_id: str | None = Query(default=None),

    db: Session = Depends(get_db)
):
    # =========================
    # Normalize input
    # =========================
    fleet = fleet.strip() if fleet else None
    plant = remap_plant_code(plant.strip()) if plant else None
    if fleet:
        # fleet ไม่มีแพล้นท์ (สระบุรี+บางปะกง) → แถวโควต้าเดียว NO_PLANT
        plant = leave_plant(fleet, plant)
    driver_id = str(driver_id).strip() if driver_id else None

    # =========================
    # Date range
    # =========================
    days = pycal.monthrange(year, month)[1]

    start_date = date(year, month, 1)
    end_date = date(year, month, days)

    # =========================
    # Daily quota query
    # =========================
    quota_query = db.query(LeaveDailyQuota).filter(
        LeaveDailyQuota.date >= start_date,
        LeaveDailyQuota.date <= end_date
    )

    if fleet:
        quota_query = quota_query.filter(LeaveDailyQuota.fleet == fleet)

    if plant:
        quota_query = quota_query.filter(LeaveDailyQuota.plant == plant)

    quota_rows = quota_query.order_by(
        LeaveDailyQuota.date.asc(),
        LeaveDailyQuota.fleet.asc(),
        LeaveDailyQuota.plant.asc()
    ).all()

    # =========================
    # Fleet-level daily quota (from MonthlyLeaveQuota)
    # fleet_daily_quota = max bookings allowed across ALL plants in fleet per day
    # =========================
    fleet_daily_quota: int | None = None
    if fleet:
        monthly_quota = db.query(MonthlyLeaveQuota).filter(
            MonthlyLeaveQuota.fleet == fleet,
            MonthlyLeaveQuota.year == year,
            MonthlyLeaveQuota.month == month,
            MonthlyLeaveQuota.is_latest == True
        ).first()
        if monthly_quota:
            fleet_daily_quota = monthly_quota.daily_quota

    # =========================
    # Booking query (plant-level — filtered)
    # =========================
    booking_query = db.query(
        DriverLeaveBooking.booking_id,
        DriverLeaveBooking.leave_date,
        DriverLeaveBooking.fleet,
        DriverLeaveBooking.plant,
        DriverLeaveBooking.driver_id,
        DriverLeaveBooking.status,
        DriverLeaveBooking.leave_type,
        DriverLeaveBooking.remark
    ).filter(
        DriverLeaveBooking.leave_date >= start_date,
        DriverLeaveBooking.leave_date <= end_date,
        DriverLeaveBooking.status.in_(["pending", "approve"])
    )

    if fleet:
        booking_query = booking_query.filter(DriverLeaveBooking.fleet == fleet)

    if plant:
        booking_query = booking_query.filter(DriverLeaveBooking.plant == plant)

    bookings = booking_query.all()

    # =========================
    # Fleet-level booking count per day (all plants, no plant filter)
    # used to check if fleet daily_quota is reached
    # =========================
    fleet_used_per_day: dict[date, int] = {}
    if fleet and fleet_daily_quota is not None:
        fleet_bookings = db.query(DriverLeaveBooking.leave_date).filter(
            DriverLeaveBooking.leave_date >= start_date,
            DriverLeaveBooking.leave_date <= end_date,
            DriverLeaveBooking.fleet == fleet,
            DriverLeaveBooking.status.in_(["pending", "approve"])
        ).all()
        for b in fleet_bookings:
            fleet_used_per_day[b.leave_date] = fleet_used_per_day.get(b.leave_date, 0) + 1

    # =========================
    # Batch lookup driver_name / plant_name
    # =========================
    driver_ids = list({b.driver_id for b in bookings})
    plant_codes = list({remap_plant_code(r.plant) for r in quota_rows})

    drivers = db.query(MasterDriver).filter(
        MasterDriver.driver_id.in_(driver_ids)
    ).all()
    plants = db.query(PlantMaster).filter(
        PlantMaster.plant_code.in_(plant_codes)
    ).all()

    driver_name_map = {
        str(d.driver_id): f"{d.first_name} {d.last_name}"
        for d in drivers
    }
    plant_name_map = {
        (p.plant_code, p.fleet): p.plant_name
        for p in plants
    }

    # =========================
    # Group booking by date + fleet + plant
    # =========================
    calendar_map = defaultdict(list)
    my_calendar_map = {}

    for b in bookings:
        key = (b.leave_date, b.fleet, remap_plant_code(b.plant))

        booking_item = {
            "booking_id": b.booking_id,
            "driver_id": b.driver_id,
            "driver_name": driver_name_map.get(str(b.driver_id)),
            "status": b.status,
            "leave_type": b.leave_type,
            "remark": b.remark
        }

        calendar_map[key].append(booking_item)

        if driver_id and str(b.driver_id) == driver_id:
            my_calendar_map[key] = booking_item

    # =========================
    # Build response
    # =========================
    result = []

    for r in quota_rows:
        r_plant = remap_plant_code(r.plant)
        key = (r.date, r.fleet, r_plant)

        bookings_on_day = calendar_map[key]
        used = len(bookings_on_day)
        remaining = max(0, r.quota - used)

        fleet_used = fleet_used_per_day.get(r.date, 0)
        fleet_is_full = (
            fleet_daily_quota is not None and fleet_used >= fleet_daily_quota
        )

        item = {
            "date": r.date,
            "fleet": r.fleet,
            "plant": r_plant,
            "plant_name": plant_name_map.get((r_plant, r.fleet)),
            "quota": r.quota,
            "used": used,
            "remaining": remaining,
            "is_full": (used >= r.quota) or fleet_is_full,
            "bookings": bookings_on_day
        }

        # ถ้ามี driver_id ค่อยเพิ่ม driver_booking
        if driver_id:
            item["driver_booking"] = my_calendar_map.get(key)

        result.append(item)

    return {
        "status": "success",
        "filters": {
            "year": year,
            "month": month,
            "fleet": fleet,
            "plant": plant,
            "driver_id": driver_id
        },
        "data": result
    }
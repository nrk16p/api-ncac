from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session
from sqlalchemy import func, text, cast, Date
from datetime import date, datetime
import calendar
import hashlib

from database import get_db
from models.leave_booking.booking import DriverLeaveBooking
from models.leave_booking.daily_quota import LeaveDailyQuota
from models.leave_booking.monthly_quota import MonthlyLeaveQuota
from models.leave_booking.blackout import LeaveBlackout
from models.master.plant import PlantMaster
from models.master_model import MasterDriver
from .plant import remap_plant_code
from .sbp import leave_plant

router = APIRouter(prefix="/booking")


# ======================================================
# 🧠 Helper: parse date safely
# ======================================================
def parse_date(d):
    if isinstance(d, date):
        return d

    try:
        return datetime.strptime(d, "%Y-%m-%d").date()
    except Exception:
        raise HTTPException(400, "invalid date format (use YYYY-MM-DD)")


# ======================================================
# 🧠 Helper: blackout
# ======================================================
def is_blackout(db, fleet, plant, d):
    return db.query(LeaveBlackout).filter(
        LeaveBlackout.fleet == fleet,
        (LeaveBlackout.plant == plant) | (LeaveBlackout.plant.is_(None)),
        LeaveBlackout.start_date <= d,
        LeaveBlackout.end_date >= d
    ).first()


# ======================================================
# 🧠 Helper: monthly leave limit per driver
# Rule:
# - month 31 days => max leave 4 days
# - month 30 days => max leave 3 days
# - month 29 days => max leave 2 days
# - month 28 days => max leave 1 day
# - month 27 days => max leave 0 day
# ======================================================
def get_driver_monthly_limit(year: int, month: int) -> int:
    days_in_month = calendar.monthrange(year, month)[1]
    return max(0, days_in_month - 27)


# ======================================================
# 🔒 Helper: advisory lock per driver
# Serializes concurrent bookings for the same driver so the
# monthly limit check + insert is atomic. Lock is transaction-
# scoped — released automatically on commit or rollback.
# ======================================================
def acquire_driver_lock(db: Session, driver_id: str):
    key = int(hashlib.md5(driver_id.encode()).hexdigest()[:8], 16) % (2 ** 31)
    db.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": key})


# ======================================================
# 🧠 Helper: validate booking quota
# Rule:
# 1) 1 plant / 1 day cannot exceed LeaveDailyQuota.quota
# 2) all plants combined / fleet / day cannot exceed MonthlyLeaveQuota.daily_quota
# ======================================================
def validate_booking_quota(
    db: Session,
    fleet: str,
    plant: str,
    leave_date: date,
    exclude_booking_id: int | None = None
):
    # =========================
    # 1) Plant daily quota — lock row to prevent concurrent overbooking
    # =========================
    quota = db.query(LeaveDailyQuota).filter(
        LeaveDailyQuota.fleet == fleet,
        LeaveDailyQuota.plant == plant,
        LeaveDailyQuota.date == leave_date
    ).with_for_update().first()

    if not quota:
        raise HTTPException(
            status_code=400,
            detail="no quota"
        )

    plant_used_query = db.query(
        func.count(DriverLeaveBooking.booking_id)
    ).filter(
        DriverLeaveBooking.fleet == fleet,
        DriverLeaveBooking.plant == plant,
        DriverLeaveBooking.leave_date == leave_date,
        DriverLeaveBooking.status.in_(["pending", "approve"])
    )

    if exclude_booking_id:
        plant_used_query = plant_used_query.filter(
            DriverLeaveBooking.booking_id != exclude_booking_id
        )

    plant_used = plant_used_query.scalar() or 0

    if plant_used >= quota.quota:
        raise HTTPException(
            status_code=400,
            detail="จำนวนโควต้าของวันดังกล่าวเต็มแล้ว (plant quota full)"
        )

    # =========================
    # 2) Fleet daily quota — lock row to prevent concurrent overbooking
    # =========================
    monthly_quota = db.query(MonthlyLeaveQuota).filter(
        MonthlyLeaveQuota.fleet == fleet,
        MonthlyLeaveQuota.year == leave_date.year,
        MonthlyLeaveQuota.month == leave_date.month,
        MonthlyLeaveQuota.is_latest == True,
        MonthlyLeaveQuota.is_active == True
    ).with_for_update().first()

    if not monthly_quota:
        raise HTTPException(
            status_code=400,
            detail="monthly quota not found or inactive"
        )

    fleet_used_query = db.query(
        func.count(DriverLeaveBooking.booking_id)
    ).filter(
        DriverLeaveBooking.fleet == fleet,
        DriverLeaveBooking.leave_date == leave_date,
        DriverLeaveBooking.status.in_(["pending", "approve"])
    )

    if exclude_booking_id:
        fleet_used_query = fleet_used_query.filter(
            DriverLeaveBooking.booking_id != exclude_booking_id
        )

    fleet_used = fleet_used_query.scalar() or 0

    if fleet_used >= monthly_quota.daily_quota:
        raise HTTPException(
            status_code=400,
            detail="จำนวนโควต้าของวันดังกล่าวเต็มแล้ว (fleet daily quota full)"
        )

    return {
        "plant_quota": quota.quota,
        "plant_used": plant_used,
        "plant_remaining": max(0, quota.quota - plant_used),
        "fleet_daily_quota": monthly_quota.daily_quota,
        "fleet_used": fleet_used,
        "fleet_remaining": max(0, monthly_quota.daily_quota - fleet_used)
    }


# ======================================================
# 🚀 USERS CREATE BOOKING
# ======================================================
@router.post("/driver")
def create_booking(payload: dict, db: Session = Depends(get_db)):
    # =========================
    # 🔥 normalize input
    # =========================
    fleet            = str(payload.get("fleet")             or "").strip()
    plant            = str(payload.get("plant")             or "").strip()
    plant            = leave_plant(fleet, plant)
    driver_id        = str(payload.get("driver_id")         or "").strip()
    created_by_admin = str(payload.get("created_by_admin")  or "").strip()
    d = parse_date(payload.get("leave_date"))

    if not fleet or not plant or not driver_id:
        raise HTTPException(400, "missing required fields")

    is_admin_override = bool(created_by_admin)

    # =========================
    # 🔁 duplicate check (always enforce)
    # same driver cannot book same day
    # =========================
    exists = db.query(DriverLeaveBooking).filter(
        DriverLeaveBooking.fleet == fleet,
        DriverLeaveBooking.plant == plant,
        DriverLeaveBooking.driver_id == driver_id,
        DriverLeaveBooking.leave_date == d
    ).first()

    if exists:
        raise HTTPException(400, "already booked")

    monthly_limit  = None
    current_used   = None
    quota_summary  = None

    if is_admin_override:
        # =========================
        # ⚡ ADMIN OVERRIDE — skip blackout / monthly limit / quota / daily submission limit
        # =========================
        pass

    else:
        # =========================
        # 🚫 daily submission limit
        # normal user can only submit 1 booking per calendar day
        # =========================
        today_count = db.query(
            func.count(DriverLeaveBooking.booking_id)
        ).filter(
            DriverLeaveBooking.driver_id == driver_id,
            cast(DriverLeaveBooking.created_at, Date) == date.today()
        ).scalar() or 0

        if today_count >= 1:
            raise HTTPException(
                400,
                "สามารถสร้างการจองได้เพียง 1 ครั้งต่อวัน"
            )

        # =========================
        # 🚫 blackout
        # =========================
        if is_blackout(db, fleet, plant, d):
            raise HTTPException(400, "blackout")

        # =========================
        # 🚧 monthly driver limit
        # each driver must work at least 27 days/month
        # Acquire advisory lock first to serialize concurrent requests
        # for the same driver — prevents two requests from both reading
        # current_used=N and both passing the limit check simultaneously.
        # =========================
        acquire_driver_lock(db, driver_id)

        year = d.year
        month = d.month
        month_days = calendar.monthrange(year, month)[1]
        month_start = date(year, month, 1)
        month_end = date(year, month, month_days)

        monthly_limit = get_driver_monthly_limit(year, month)

        current_used = db.query(
            func.count(DriverLeaveBooking.booking_id)
        ).filter(
            DriverLeaveBooking.driver_id == driver_id,
            DriverLeaveBooking.leave_date >= month_start,
            DriverLeaveBooking.leave_date <= month_end,
            DriverLeaveBooking.status.in_(["pending", "approve"])
        ).scalar() or 0

        if current_used >= monthly_limit:
            raise HTTPException(
                400,
                f"monthly limit reached ({monthly_limit} days)"
            )

        # =========================
        # 📊 quota
        # Rule:
        # 1) this plant cannot exceed plant daily quota
        # 2) all plants combined cannot exceed fleet daily quota
        # =========================
        quota_summary = validate_booking_quota(
            db=db,
            fleet=fleet,
            plant=plant,
            leave_date=d
        )

    # =========================
    # 💾 create
    # =========================
    b = DriverLeaveBooking(
        fleet=fleet,
        plant=plant,
        driver_id=driver_id,
        leave_date=d,
        status="approve" if is_admin_override else "pending",
        leave_type=payload.get("leave_type"),
        remark=payload.get("remark"),
        created_by_admin=created_by_admin if is_admin_override else None
    )

    db.add(b)
    db.commit()
    db.refresh(b)

    data: dict = {
        "booking_id":        b.booking_id,
        "fleet":             b.fleet,
        "plant":             b.plant,
        "driver_id":         b.driver_id,
        "leave_date":        b.leave_date,
        "status":            b.status,
        "leave_type":        b.leave_type,
        "remark":            b.remark,
        "created_by_admin":  b.created_by_admin,
        "admin_override":    is_admin_override,
    }

    if not is_admin_override and monthly_limit is not None and current_used is not None:
        data["monthly_limit"] = monthly_limit
        data["current_used_after_create"] = current_used + 1
        data["remaining_monthly_quota"] = max(0, monthly_limit - (current_used + 1))

    if quota_summary:
        data["quota_summary"] = {
            "plant_quota": quota_summary["plant_quota"],
            "plant_used_after_create": quota_summary["plant_used"] + 1,
            "plant_remaining_after_create": max(
                0,
                quota_summary["plant_quota"] - (quota_summary["plant_used"] + 1)
            ),
            "fleet_daily_quota": quota_summary["fleet_daily_quota"],
            "fleet_used_after_create": quota_summary["fleet_used"] + 1,
            "fleet_remaining_after_create": max(
                0,
                quota_summary["fleet_daily_quota"] - (quota_summary["fleet_used"] + 1)
            )
        }

    return {
        "status":  "success",
        "message": "booking created (admin override)" if is_admin_override else "booking created",
        "data":    data,
    }

# ======================================================
# 🚀 ADMIN CREATE BOOKING (BYPASS_QUOTA)
# - leave_type == "emergency" => skip all quota / blackout / monthly limit
# - other leave_type           => full validation same as driver endpoint
# ======================================================
@router.post("/admin")
def create_booking_admin(payload: dict, db: Session = Depends(get_db)):
    # =========================
    # 🔥 normalize input
    # =========================
    fleet = str(payload.get("fleet") or "").strip()
    plant = str(payload.get("plant") or "").strip()
    plant = leave_plant(fleet, plant)
    driver_id = str(payload.get("driver_id") or "").strip()
    leave_type = str(payload.get("leave_type") or "").strip().lower()
    d = parse_date(payload.get("leave_date"))

    if not fleet or not plant or not driver_id or not leave_type:
        raise HTTPException(400, "missing required fields: fleet, plant, driver_id, leave_date, leave_type")

    is_emergency = leave_type == "emergency"

    # =========================
    # 🔁 duplicate check (always enforce)
    # same driver cannot book same day + plant
    # =========================
    exists = db.query(DriverLeaveBooking).filter(
        DriverLeaveBooking.fleet == fleet,
        DriverLeaveBooking.plant == plant,
        DriverLeaveBooking.driver_id == driver_id,
        DriverLeaveBooking.leave_date == d
    ).first()

    if exists:
        raise HTTPException(400, "already booked")

    quota_summary = None

    if is_emergency:
        # =========================
        # ⚡ EMERGENCY — bypass all quota checks
        # =========================
        bypass_note = "emergency bypass: quota / blackout / monthly limit skipped"

    else:
        # =========================
        # 🚫 blackout
        # =========================
        if is_blackout(db, fleet, plant, d):
            raise HTTPException(400, "blackout")

        # =========================
        # 🚧 monthly driver limit
        # =========================
        acquire_driver_lock(db, driver_id)

        year = d.year
        month = d.month
        month_days = calendar.monthrange(year, month)[1]
        month_start = date(year, month, 1)
        month_end = date(year, month, month_days)

        monthly_limit = get_driver_monthly_limit(year, month)

        current_used = db.query(
            func.count(DriverLeaveBooking.booking_id)
        ).filter(
            DriverLeaveBooking.driver_id == driver_id,
            DriverLeaveBooking.leave_date >= month_start,
            DriverLeaveBooking.leave_date <= month_end,
            DriverLeaveBooking.status.in_(["pending", "approve"])
        ).scalar() or 0

        if current_used >= monthly_limit:
            raise HTTPException(
                400,
                f"monthly limit reached ({monthly_limit} days)"
            )

        # =========================
        # 📊 quota
        # =========================
        quota_summary = validate_booking_quota(
            db=db,
            fleet=fleet,
            plant=plant,
            leave_date=d
        )

        bypass_note = None

    # =========================
    # 💾 create
    # status default = "approve" for admin booking
    # =========================
    b = DriverLeaveBooking(
        fleet=fleet,
        plant=plant,
        driver_id=driver_id,
        leave_date=d,
        status=payload.get("status", "approve"),
        leave_type=leave_type,
        remark=payload.get("remark")
    )

    db.add(b)
    db.commit()
    db.refresh(b)

    response = {
        "status": "success",
        "message": "admin booking created",
        "bypass": is_emergency,
        "bypass_note": bypass_note,
        "data": {
            "booking_id": b.booking_id,
            "fleet": b.fleet,
            "plant": b.plant,
            "driver_id": b.driver_id,
            "leave_date": b.leave_date,
            "status": b.status,
            "leave_type": b.leave_type,
            "remark": b.remark
        }
    }

    if quota_summary:
        response["data"]["quota_summary"] = {
            "plant_quota": quota_summary["plant_quota"],
            "plant_used_after_create": quota_summary["plant_used"] + 1,
            "plant_remaining_after_create": max(
                0,
                quota_summary["plant_quota"] - (quota_summary["plant_used"] + 1)
            ),
            "fleet_daily_quota": quota_summary["fleet_daily_quota"],
            "fleet_used_after_create": quota_summary["fleet_used"] + 1,
            "fleet_remaining_after_create": max(
                0,
                quota_summary["fleet_daily_quota"] - (quota_summary["fleet_used"] + 1)
            )
        }

    return response


# ======================================================
# 📄 MY BOOKING
# ======================================================
@router.get("/my")
def get_my_booking(
    driver_id: str,
    year: int,
    month: int,
    db: Session = Depends(get_db)
):
    driver_id = str(driver_id).strip()

    month_days = calendar.monthrange(year, month)[1]
    start = date(year, month, 1)
    end = date(year, month, month_days)

    monthly_limit = get_driver_monthly_limit(year, month)

    data = db.query(DriverLeaveBooking).filter(
        DriverLeaveBooking.driver_id == driver_id,
        DriverLeaveBooking.leave_date >= start,
        DriverLeaveBooking.leave_date <= end
    ).order_by(
        DriverLeaveBooking.leave_date.asc()
    ).all()

    current_used = db.query(
        func.count(DriverLeaveBooking.booking_id)
    ).filter(
        DriverLeaveBooking.driver_id == driver_id,
        DriverLeaveBooking.leave_date >= start,
        DriverLeaveBooking.leave_date <= end,
        DriverLeaveBooking.status.in_(["pending", "approve"])
    ).scalar() or 0

    return {
        "status": "success",
        "data": data,
        "summary": {
            "driver_id": driver_id,
            "year": year,
            "month": month,
            "days_in_month": month_days,
            "monthly_limit": monthly_limit,
            "current_used": current_used,
            "remaining_monthly_quota": max(0, monthly_limit - current_used)
        }
    }


# ======================================================
# 📄 ADMIN BOOKING
# ======================================================
@router.get("/admin")
def get_admin_booking(
    year: int | None = None,
    month: int | None = None,
    fleet: str | None = None,
    plant: str | None = None,
    db: Session = Depends(get_db)
):
    # =========================
    # Normalize filters
    # =========================
    fleet = [f.strip() for f in fleet.split(",") if f.strip()] if fleet else None
    plant = remap_plant_code(plant.strip()) if plant else None

    query = db.query(DriverLeaveBooking)

    # =========================
    # Filter by year/month
    # =========================
    if year and month:
        month_days = calendar.monthrange(year, month)[1]
        start = date(year, month, 1)
        end = date(year, month, month_days)

        query = query.filter(
            DriverLeaveBooking.leave_date >= start,
            DriverLeaveBooking.leave_date <= end
        )

    elif year and not month:
        start = date(year, 1, 1)
        end = date(year, 12, 31)

        query = query.filter(
            DriverLeaveBooking.leave_date >= start,
            DriverLeaveBooking.leave_date <= end
        )

    elif month and not year:
        raise HTTPException(
            status_code=400,
            detail="year is required when month is provided"
        )

    # =========================
    # Optional fleet / plant filter
    # =========================
    if fleet:
        query = query.filter(DriverLeaveBooking.fleet.in_(fleet))

    if plant:
        query = query.filter(DriverLeaveBooking.plant == plant)

    # =========================
    # Get data
    # =========================
    data = query.order_by(
        DriverLeaveBooking.leave_date.asc(),
        DriverLeaveBooking.fleet.asc(),
        DriverLeaveBooking.plant.asc(),
        DriverLeaveBooking.driver_id.asc()
    ).all()

    # =========================
    # Batch lookup driver_name / plant_name
    # =========================
    driver_ids = list({b.driver_id for b in data})
    plant_fleet_pairs = list({(remap_plant_code(b.plant), b.fleet) for b in data})
    plant_codes = list({p for p, _ in plant_fleet_pairs})

    drivers = db.query(MasterDriver).filter(
        MasterDriver.driver_id.in_(driver_ids)
    ).all() if driver_ids else []

    plants = db.query(PlantMaster).filter(
        PlantMaster.plant_code.in_(plant_codes)
    ).all() if plant_codes else []

    driver_map = {
        str(d.driver_id): f"{d.first_name} {d.last_name}"
        for d in drivers
    }

    plant_map = {
        (p.plant_code, p.fleet): p.plant_name
        for p in plants
    }

    result = []
    for b in data:
        b_plant = remap_plant_code(b.plant)
        result.append({
            "booking_id": b.booking_id,
            "driver_id": b.driver_id,
            "driver_name": driver_map.get(str(b.driver_id)),
            "fleet": b.fleet,
            "plant": b_plant,
            "plant_name": plant_map.get((b_plant, b.fleet)),
            "leave_date": b.leave_date,
            "leave_type": b.leave_type,
            "status": b.status,
            "remark": b.remark,
            "created_at": b.created_at,
        })

    # =========================
    # Summary
    # =========================
    total = len(data)
    pending = len([x for x in data if x.status == "pending"])
    approve = len([x for x in data if x.status == "approve"])
    reject = len([x for x in data if x.status == "reject"])
    cancel = len([x for x in data if x.status == "cancel"])

    return {
        "status": "success",
        "filters": {
            "year": year,
            "month": month,
            "fleet": fleet,
            "plant": plant
        },
        "summary": {
            "total": total,
            "pending": pending,
            "approve": approve,
            "reject": reject,
            "cancel": cancel
        },
        "data": result
    }


# ======================================================
# 🔄 UPDATE BOOKING STATUS
# ======================================================
@router.put("/{booking_id}/status")
def update_booking_status(
    booking_id: int,
    payload: dict,
    db: Session = Depends(get_db)
):
    # =========================
    # Normalize input
    # =========================
    new_status = str(payload.get("status") or "").strip().lower()
    admin_remark = payload.get("admin_remark")

    allowed_status = ["pending", "approve", "reject", "cancel"]

    if new_status not in allowed_status:
        raise HTTPException(
            status_code=400,
            detail=f"invalid status. allowed: {allowed_status}"
        )

    # =========================
    # Find booking
    # =========================
    booking = db.query(DriverLeaveBooking).filter(
        DriverLeaveBooking.booking_id == booking_id
    ).first()

    if not booking:
        raise HTTPException(
            status_code=404,
            detail="ไม่พบการจองนี้ในระบบ"
        )

    # =========================
    # Validate quota before approve
    # =========================
    # Case:
    # - current status = reject/cancel
    # - admin changes to approve
    # Need to re-check plant quota and fleet daily quota
    #
    # If current status is already pending or approve,
    # it is already counted in used quota, so skip this check.
    # =========================
    booking_plant = remap_plant_code(booking.plant)

    if new_status == "approve" and booking.status not in ["pending", "approve"]:
        validate_booking_quota(
            db=db,
            fleet=booking.fleet,
            plant=booking_plant,
            leave_date=booking.leave_date,
            exclude_booking_id=booking.booking_id
        )

    # =========================
    # Update status
    # =========================
    booking.status = new_status

    # Optional: append admin remark into existing remark
    if admin_remark:
        old_remark = booking.remark or ""
        booking.remark = f"{old_remark}\n[ADMIN] {admin_remark}".strip()

    db.commit()
    db.refresh(booking)

    return {
        "status": "success",
        "message": "booking status updated",
        "data": {
            "booking_id": booking.booking_id,
            "fleet": booking.fleet,
            "plant": booking_plant,
            "driver_id": booking.driver_id,
            "leave_date": booking.leave_date,
            "status": booking.status,
            "leave_type": booking.leave_type,
            "remark": booking.remark
        }
    }


# ====================================================== ทำเส้น by pass หลังบ้าน ======================================================
from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import func
from sqlalchemy.orm import Session
from pydantic import BaseModel
from typing import List, Optional
from database import get_db
from models import MasterDriver
from models.master.plant import PlantMaster
from routes.leave_booking.sbp import sbp_fleet_of
from sqlalchemy.dialects.postgresql import insert

router = APIRouter(prefix="/masterdrivers", tags=["Master Drivers Data"])

class MasterDriverBase(BaseModel):
    first_name: Optional[str] = None
    last_name: Optional[str] = None
    site_id: Optional[int] = None
    driver_role_id: Optional[int] = None



class MasterDriverCreate(MasterDriverBase):
    first_name: str
    last_name: str
    site_id: int
    driver_role_id: int
    driver_id: str
    client_name: Optional[str] = None
    plant_code: Optional[str] = None
    plant_name: Optional[str] = None
    truck_number: Optional[str] = None
    truck_type: Optional[str] = None
    status: Optional[str] = None

    number_plate: Optional[str] = None
    month_year: Optional[str] = None

class MasterDriverResponse(MasterDriverBase):
    driver_id: str
    first_name: str
    last_name: str
    site_id: int
    driver_role_id: int
    client_name: Optional[str] = None
    plant_code: Optional[str] = None
    plant_name: Optional[str] = None
    fleet: Optional[str] = None
    truck_number: Optional[str] = None
    truck_type: Optional[str] = None
    status: Optional[str] = None

    number_plate: Optional[str] = None
    month_year: Optional[str] = None
    class Config:
        orm_mode = True

@router.post("/", response_model=MasterDriverResponse, status_code=201)
def create_driver(payload: MasterDriverCreate, db: Session = Depends(get_db)):
    d = MasterDriver(
        first_name=payload.first_name,
        last_name=payload.last_name,
        site_id=payload.site_id,
        driver_role_id=payload.driver_role_id , driver_id=payload.driver_id
    )
    db.add(d)
    db.commit()
    db.refresh(d)
    return d

@router.get("/", response_model=List[MasterDriverResponse])
def get_drivers(db: Session = Depends(get_db)):
    return db.query(MasterDriver).all()


@router.post("/bulk-upsert")
def upsert_drivers(payload: List[MasterDriverCreate], db: Session = Depends(get_db)):

    stmt = insert(MasterDriver).values([p.dict() for p in payload])

    stmt = stmt.on_conflict_do_update(
        index_elements=['driver_id'],  # unique key
        set_={
            "first_name": stmt.excluded.first_name,
            "last_name": stmt.excluded.last_name,
            "site_id": stmt.excluded.site_id,
            "driver_role_id": stmt.excluded.driver_role_id,
            "client_name": stmt.excluded.client_name,
            "plant_code": stmt.excluded.plant_code,
            "plant_name": stmt.excluded.plant_name,
            "truck_number": stmt.excluded.truck_number,
            "truck_type": stmt.excluded.truck_type,
            "number_plate": stmt.excluded.number_plate,
            "month_year": stmt.excluded.month_year,
        }
    )

    db.execute(stmt)
    db.commit()

    return {"message": "Upsert success"}


@router.get("/option_plant")
def get_unique_dimensions(db: Session = Depends(get_db)):

    result = db.query(
        MasterDriver.client_name,
        MasterDriver.plant_code,
        MasterDriver.plant_name
    ).filter(
        MasterDriver.client_name.isnot(None),
        MasterDriver.plant_code.isnot(None),
        MasterDriver.plant_name.isnot(None)
    ).distinct().all()

    options = [
        {
            "client_name": r.client_name,
            "plant_code": r.plant_code,
            "plant_name": r.plant_name
        }
        for r in result
    ]

    # plant_master plants with no drivers yet: client_name = most common client
    # among drivers of the same fleet (fleet with no drivers -> skipped)
    fleet_clients = db.query(
        PlantMaster.fleet,
        MasterDriver.client_name,
        func.count().label("n")
    ).join(
        PlantMaster, PlantMaster.plant_code == MasterDriver.plant_code
    ).filter(
        MasterDriver.client_name.isnot(None)
    ).group_by(
        PlantMaster.fleet, MasterDriver.client_name
    ).all()

    fleet_client = {}
    for r in sorted(fleet_clients, key=lambda r: (-r.n, r.client_name)):
        fleet_client.setdefault(r.fleet, r.client_name)

    known_codes = {o["plant_code"] for o in options}
    added = set()
    plants = db.query(PlantMaster).filter(
        PlantMaster.plant_name.isnot(None)
    ).order_by(PlantMaster.plant_code, PlantMaster.fleet).all()

    for p in plants:
        client_name = fleet_client.get(p.fleet)
        if p.plant_code in known_codes or not client_name:
            continue
        if (client_name, p.plant_code) in added:
            continue
        added.add((client_name, p.plant_code))
        options.append({
            "client_name": client_name,
            "plant_code": p.plant_code,
            "plant_name": p.plant_name
        })

    return options


@router.get("/{driver_id}", response_model=MasterDriverResponse)
def get_driver_by_id(driver_id: str, db: Session = Depends(get_db)):
    driver = db.query(MasterDriver).filter(MasterDriver.driver_id == driver_id).first()
    if not driver:
        raise HTTPException(status_code=404, detail="Driver not found")

    plant = db.query(PlantMaster).filter(
        PlantMaster.plant_code == driver.plant_code,
        PlantMaster.truck_type == driver.truck_type
    ).first() if driver.plant_code and driver.truck_type else None

    return {
        "driver_id": driver.driver_id,
        "first_name": driver.first_name,
        "last_name": driver.last_name,
        "site_id": driver.site_id,
        "driver_role_id": driver.driver_role_id,
        "client_name": driver.client_name,
        "plant_code": driver.plant_code,
        "plant_name": driver.plant_name,
        # สระบุรี+บางปะกง ไม่มีใน plant_master → fleet จากชื่อลูกค้า
        "fleet": plant.fleet if plant else sbp_fleet_of(driver.site_id, driver.client_name),
        "truck_number": driver.truck_number,
        "truck_type": driver.truck_type,
        "status": driver.status,
        "number_plate": driver.number_plate,
        "month_year": driver.month_year,
    }
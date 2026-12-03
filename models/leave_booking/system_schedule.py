from sqlalchemy import Column, Integer, Boolean, String, Text, DateTime
from sqlalchemy.sql import func
from database import Base


class LeaveSystemSchedule(Base):
    """ช่วงเปิดรับจองวันลา (แอป พจส.) — แถวเดียว id=1 · เดิมอยู่ในหน่วยความจำ หายทุกครั้งที่รีสตาร์ต"""
    __tablename__ = "leave_system_schedule"

    id = Column(Integer, primary_key=True)
    override = Column(Boolean, nullable=False, default=False)
    start = Column(String(16), nullable=False, default="")  # YYYY-MM-DDTHH:mm เวลาไทย
    end = Column(String(16), nullable=False, default="")
    closed_fleets = Column(Text, nullable=False, default="[]")  # JSON array ของชื่อลูกค้าที่ปิด
    updated_at = Column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())

-- จองวันลา 3/12/2026: เก็บช่วงเปิดรับจอง + ลูกค้าที่ปิด ลงตาราง (เดิมอยู่ในหน่วยความจำ หายทุกครั้งที่ Render รีสตาร์ต)
-- create_all สร้างให้เองตอนบูต (models/__init__.py) · ไฟล์นี้ไว้รันมือเมื่อ create_all ถูกข้าม · รันซ้ำได้

CREATE TABLE IF NOT EXISTS leave_system_schedule (
  id            INTEGER PRIMARY KEY,
  override      BOOLEAN NOT NULL DEFAULT FALSE,
  start         VARCHAR(16) NOT NULL DEFAULT '',
  "end"         VARCHAR(16) NOT NULL DEFAULT '',
  closed_fleets TEXT NOT NULL DEFAULT '[]',
  updated_at    TIMESTAMPTZ DEFAULT now()
);

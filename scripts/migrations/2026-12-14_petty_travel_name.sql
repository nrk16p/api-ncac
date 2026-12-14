-- เงินสดย่อย 14/12/2026: เปลี่ยนชื่อประเภท TRAVEL "ค่าเดินทางคนขับ" → "ค่าเดินทางคนขับ และพนักงาน" (Bew สั่ง)
-- แก้แค่ชื่อที่แสดง (name_th) · code/spec ไม่แตะ · ไม่ต้อง deploy โค้ด (FE อ่านชื่อจาก DB) · รันซ้ำได้

BEGIN;

UPDATE fin_petty_expense_types
SET name_th = 'ค่าเดินทางคนขับ และพนักงาน',
    updated_at = now(),
    updated_by = 'migration-2026-12-14'
WHERE code = 'TRAVEL'
  AND name_th <> 'ค่าเดินทางคนขับ และพนักงาน';

COMMIT;

-- ตรวจหลังรัน: SELECT code, name_th FROM fin_petty_expense_types WHERE code = 'TRAVEL';

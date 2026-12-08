-- เงินสดย่อย 8/12/2026: แถวรายการเก็บช่องที่ไม่มีคอลัมน์ของตัวเองได้ (Bew อนุมัติ "extra JSONB")
-- ใช้กับค่าทางด่วน/ค่าเดินทางคนขับที่กรอกได้หลายแถว: ขึ้นด่าน/ลงด่าน/เหตุที่ใช้/บริการ/เที่ยว/เลขที่ใบเสร็จ
-- เพิ่มคอลัมน์ nullable อย่างเดียว ไม่กระทบโค้ดเดิม · รันก่อน deploy BE ได้ · รันซ้ำได้

BEGIN;
ALTER TABLE fin_petty_claim_items ADD COLUMN IF NOT EXISTS extra JSONB;
COMMIT;

-- ถอย: ALTER TABLE fin_petty_claim_items DROP COLUMN IF EXISTS extra;  (ทิ้งไว้ได้ ไม่มีผลกับโค้ดเก่า)

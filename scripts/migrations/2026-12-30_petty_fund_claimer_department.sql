-- เงินสดย่อย 30/12/2026 (ผู้ใช้สั่ง): วงเงินผูกแผนกผู้เบิกได้ — ศลบ ยานยนต์ แยก 2 วงตาม org
--   แผนกควบคุมสภาพยานยนต์ (department_id 25) → วงของสุเมธ 690410 · แผนกอื่นของยานยนต์ลาดกระบัง → วงของปริยากร 690692
-- claimer_department_id = departments.department_id ของผู้เบิกที่ใช้วงนี้ · NULL = ทุกแผนกของฝ่ายนั้น (แบบเดิม)
-- เปิดได้วงเดียวต่อ สาขา + ฝ่าย + แผนกผู้เบิก (เดิม: วงเดียวต่อสาขา + ฝ่าย)
-- **รันก่อน deploy BE** (model มีคอลัมน์ใหม่ SELECT วงเงินจะพังถ้ายังไม่มี) · additive · รันซ้ำได้

BEGIN;
ALTER TABLE fin_petty_funds ADD COLUMN IF NOT EXISTS claimer_department_id integer NULL;
DROP INDEX IF EXISTS uq_fin_petty_funds_active;
CREATE UNIQUE INDEX uq_fin_petty_funds_active
  ON fin_petty_funds (branch_code, division_code, COALESCE(claimer_department_id, 0)) WHERE is_active;
COMMIT;

-- ตรวจ: SELECT id, branch_code, division_code, claimer_department_id, holder_employee_id, is_active
--       FROM fin_petty_funds ORDER BY branch_code, division_code, id;

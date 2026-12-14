-- เงินสดย่อย 14/12/2026 (Bew): ขั้นผู้บริหารของค่าเดินทางยอดสูง — ผู้จัดการฝ่าย → ผู้บริหารสายงาน (services/finance/petty_exec.py)
-- additive: สถานะใหม่ 2 ตัวใน CHECK + คอลัมน์คนกด/เวลา · รันก่อน deploy BE ได้ · รันซ้ำได้
-- ยังไม่เปิดใช้จนกว่าจะรัน 2026-12-14e (spec exec_approval ของ TRAVEL)

BEGIN;
ALTER TABLE fin_petty_claims ADD COLUMN IF NOT EXISTS div_mgr_approved_by varchar(50);
ALTER TABLE fin_petty_claims ADD COLUMN IF NOT EXISTS div_mgr_approved_at timestamptz;
ALTER TABLE fin_petty_claims ADD COLUMN IF NOT EXISTS path_exec_approved_by varchar(50);
ALTER TABLE fin_petty_claims ADD COLUMN IF NOT EXISTS path_exec_approved_at timestamptz;
ALTER TABLE fin_petty_claims DROP CONSTRAINT IF EXISTS ck_fin_petty_claims_status;
ALTER TABLE fin_petty_claims ADD CONSTRAINT ck_fin_petty_claims_status CHECK (status IN
  ('PENDING_HEAD', 'PENDING_DIV_MGR', 'PENDING_PATH_EXEC', 'PENDING_APPROVAL', 'RETURNED', 'APPROVED', 'CLEAR_PENDING',
   'AWAITING_REVIEW', 'SENT_BACK', 'REVIEWED', 'CLOSED', 'TRANSFERRED', 'CANCELLED'));
COMMIT;

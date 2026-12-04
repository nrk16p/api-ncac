-- เงินสดย่อย 4/12/2026 (ผู้ใช้สั่ง): สถานะ CANCELLED — ผู้เปิดใบยกเลิกเองได้เฉพาะใบที่ถูกตีกลับ (RETURNED)
-- รันก่อน deploy BE ได้ (แค่ขยายรายการสถานะ) · รันซ้ำได้

BEGIN;
ALTER TABLE fin_petty_claims DROP CONSTRAINT IF EXISTS ck_fin_petty_claims_status;
ALTER TABLE fin_petty_claims ADD CONSTRAINT ck_fin_petty_claims_status CHECK (status IN
  ('PENDING_HEAD', 'PENDING_APPROVAL', 'RETURNED', 'APPROVED', 'CLEAR_PENDING', 'AWAITING_REVIEW', 'SENT_BACK',
   'REVIEWED', 'CLOSED', 'TRANSFERRED', 'CANCELLED'));
COMMIT;

-- เงินสดย่อย 22/12/2026 (ผู้ใช้สั่ง): แจ้งบัญชีเมื่อใบที่ถึงบัญชีแล้วถูกยกเลิก (Cancel Alert)
-- cancel_alert_at = เวลาที่ใบเข้าคิวแจ้ง · แจ้งอย่างเดียว ไม่มีรับทราบ (ผู้ใช้สั่ง 22/12/2026) หน้าเว็บจำว่าเปิดอ่านแล้ว
-- **รันก่อน deploy BE** (model มีคอลัมน์ใหม่ SELECT ใบจะพังถ้ายังไม่มี) · additive · รันซ้ำได้

BEGIN;
ALTER TABLE fin_petty_claims ADD COLUMN IF NOT EXISTS cancel_alert_at timestamptz NULL;
CREATE INDEX IF NOT EXISTS ix_fin_petty_claims_cancel_alert ON fin_petty_claims (cancel_alert_at)
  WHERE cancel_alert_at IS NOT NULL;
COMMIT;

-- ตรวจ: SELECT form_id, cancel_alert_at FROM fin_petty_claims WHERE cancel_alert_at IS NOT NULL;
